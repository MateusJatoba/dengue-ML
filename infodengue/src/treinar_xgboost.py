"""Treina e avalia a regressão XGBoost sobre data/processed/base_modelagem.csv.

Divisão temporal: as primeiras 60% das semanas treinam o modelo e as 40% restantes
validam. Entre os dois conjuntos há uma folga igual ao horizonte do rótulo, para que
nenhum alvo do treino caia no período de validação.

Uso:
    python src/treinar_xgboost.py
    python src/treinar_xgboost.py --sem-clima
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from xgboost import XGBRegressor

RAIZ = Path(__file__).resolve().parent.parent
ARQ_BASE = RAIZ / "data" / "processed" / "base_modelagem.csv"
DIR_SAIDA = RAIZ / "data" / "processed" / "xgboost"

COL_DATA = "data_iniSE"
COL_ROTULO = "rotulo"
COL_PERSISTENCIA = "incidencia_atual"
CATEGORICAS = ["cidade", "estacao"]
CLIMA = ["tempmed", "umidmed", "tempmed_lag2", "tempmed_lag4", "umidmed_lag2", "umidmed_lag4"]

ATRIBUTOS_BASICOS = [
    "cidade", "casos_est", "Rt", "receptivo", "transmissao", "nivel_inc",
    "tempmed", "umidmed", "trimestre", "estacao",
]
ATRIBUTOS_EXTRAS = [
    "incidencia_atual", "inc_lag1", "inc_lag2", "inc_lag3", "inc_lag4", "inc_media4", "inc_var4",
    "tempmed_lag2", "tempmed_lag4", "umidmed_lag2", "umidmed_lag4",
]

# Combinações testadas por validação cruzada dentro do treino (a validação não participa).
GRADE = [
    dict(max_depth=d, n_estimators=n, min_child_weight=w)
    for d in (3, 5)
    for n in (200, 500)
    for w in (3, 10)
]
DOBRAS = 3

PROPORCAO_TREINO = 0.60
HORIZONTE_SEMANAS = 4
SEMENTE = 42

# Parâmetros fixos, sem ajuste: a validação não é usada para escolhê-los.
PARAMETROS = dict(
    n_estimators=400,
    learning_rate=0.05,
    max_depth=4,
    subsample=0.8,
    colsample_bytree=0.8,
    min_child_weight=3,
    tree_method="hist",
    enable_categorical=True,
    random_state=SEMENTE,
)


def metricas(y: pd.Series, previsto: np.ndarray | pd.Series) -> dict[str, float]:
    return {
        "MAE": mean_absolute_error(y, previsto),
        "RMSE": float(np.sqrt(mean_squared_error(y, previsto))),
        "R2": r2_score(y, previsto),
    }


def dividir(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.Timestamp]:
    semanas = np.sort(df[COL_DATA].unique())
    corte = semanas[int(len(semanas) * PROPORCAO_TREINO)]
    corte = pd.Timestamp(corte)
    limite_treino = corte - pd.Timedelta(weeks=HORIZONTE_SEMANAS)
    treino = df[df[COL_DATA] < limite_treino]
    validacao = df[df[COL_DATA] >= corte]
    return treino, validacao, corte


def ajustar(treino: pd.DataFrame, atributos: list[str]) -> dict:
    """Escolhe parâmetros por validação cruzada em janelas crescentes dentro do treino."""
    semanas = np.sort(treino[COL_DATA].unique())
    cortes = [semanas[int(len(semanas) * f)] for f in np.linspace(0.5, 0.875, DOBRAS)]
    melhor, melhor_mae = GRADE[0], np.inf
    for extra in GRADE:
        maes = []
        for corte in cortes:
            corte = pd.Timestamp(corte)
            a = treino[treino[COL_DATA] < corte - pd.Timedelta(weeks=HORIZONTE_SEMANAS)]
            b = treino[(treino[COL_DATA] >= corte) & (treino[COL_DATA] < corte + pd.Timedelta(weeks=52))]
            m = XGBRegressor(**{**PARAMETROS, **extra}).fit(a[atributos], a[COL_ROTULO])
            maes.append(mean_absolute_error(b[COL_ROTULO], np.clip(m.predict(b[atributos]), 0, None)))
        mae = float(np.mean(maes))
        print(f"  {extra} -> MAE médio da validação cruzada: {mae:.3f}")
        if mae < melhor_mae:
            melhor, melhor_mae = extra, mae
    print(f"Escolhido: {melhor}\n")
    return melhor


def main() -> None:
    parser = argparse.ArgumentParser(description="Regressão XGBoost da incidência de dengue.")
    parser.add_argument("--sem-clima", action="store_true", help="remove as variáveis de clima")
    parser.add_argument(
        "--conjunto",
        choices=["basico", "ampliado"],
        default="ampliado",
        help="basico: 10 atributos pedidos; ampliado: acrescenta incidência atual, lags e clima defasado",
    )
    parser.add_argument("--ajustar", action="store_true", help="escolhe parâmetros por validação cruzada")
    args = parser.parse_args()

    df = pd.read_csv(ARQ_BASE, parse_dates=[COL_DATA])
    for col in CATEGORICAS:
        df[col] = df[col].astype("category")

    atributos = list(ATRIBUTOS_BASICOS)
    if args.conjunto == "ampliado":
        atributos += ATRIBUTOS_EXTRAS
    if args.sem_clima:
        atributos = [c for c in atributos if c not in CLIMA]

    treino, validacao, corte = dividir(df)
    # Mesmas categorias nos dois conjuntos.
    for col in CATEGORICAS:
        validacao[col] = pd.Categorical(validacao[col], categories=df[col].cat.categories)

    print(f"Atributos ({len(atributos)}): {', '.join(atributos)}")
    print(
        f"Treino:    {treino[COL_DATA].min().date()} a {treino[COL_DATA].max().date()} "
        f"({len(treino)} linhas)"
    )
    print(
        f"Validação: {validacao[COL_DATA].min().date()} a {validacao[COL_DATA].max().date()} "
        f"({len(validacao)} linhas)"
    )
    print(f"Folga de {HORIZONTE_SEMANAS} semanas antes de {corte.date()} para evitar vazamento do alvo.\n")

    parametros = {**PARAMETROS, **(ajustar(treino, atributos) if args.ajustar else {})}
    modelo = XGBRegressor(**parametros)
    modelo.fit(treino[atributos], treino[COL_ROTULO])

    # Incidência não é negativa.
    previsto = np.clip(modelo.predict(validacao[atributos]), 0, None)
    y = validacao[COL_ROTULO]

    tabela = pd.DataFrame(
        {
            "XGBoost": metricas(y, previsto),
            "Persistência": metricas(y, validacao[COL_PERSISTENCIA]),
        }
    ).T
    print("Validação, todas as cidades (incidência por 100 mil):")
    print(tabela.round(3).to_string())

    por_cidade = []
    for cidade, g in validacao.assign(previsto=previsto).groupby("cidade", observed=True):
        m = metricas(g[COL_ROTULO], g["previsto"])
        p = metricas(g[COL_ROTULO], g[COL_PERSISTENCIA])
        por_cidade.append(
            {
                "cidade": cidade,
                "MAE_xgb": m["MAE"],
                "MAE_persist": p["MAE"],
                "R2_xgb": m["R2"],
                "R2_persist": p["R2"],
            }
        )
    por_cidade = pd.DataFrame(por_cidade).set_index("cidade")
    print("\nValidação por cidade:")
    print(por_cidade.round(3).to_string())

    importancia = pd.Series(modelo.feature_importances_, index=atributos).sort_values(ascending=False)
    print("\nImportância dos atributos (ganho):")
    print(importancia.round(3).to_string())

    sufixo = f"_{args.conjunto}" + ("_sem_clima" if args.sem_clima else "")
    DIR_SAIDA.mkdir(parents=True, exist_ok=True)
    modelo.save_model(DIR_SAIDA / f"modelo{sufixo}.json")
    validacao.assign(previsto=previsto)[
        [COL_DATA, "cidade", COL_ROTULO, COL_PERSISTENCIA, "previsto"]
    ].to_csv(DIR_SAIDA / f"previsoes_validacao{sufixo}.csv", index=False)
    tabela.to_csv(DIR_SAIDA / f"metricas{sufixo}.csv")
    por_cidade.to_csv(DIR_SAIDA / f"metricas_por_cidade{sufixo}.csv")
    print(f"\nSaídas em {DIR_SAIDA}")


if __name__ == "__main__":
    main()
