from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq


MEMBER_LABELS = {
    "high_probability_member": "Высокая вероятность членства",
    "probable_member": "Вероятный член",
    "uncertain": "Неопределённо",
    "probable_field": "Вероятная звезда поля",
    "high_probability_field": "Высокая вероятность звезды поля",
    "insufficient_data": "Недостаточно данных",
}


@dataclass(frozen=True)
class Comparison:
    stars: pd.DataFrame
    common: int
    first_only: int
    second_only: int
    scored_in_both: int
    transitions: pd.Series


def read_membership(path: Path, side: str) -> pd.DataFrame:
    table = pq.read_table(path, columns=["source_id", "p_member", "category"])
    ids = table["source_id"]
    if not (pa.types.is_integer(ids.type) or pa.types.is_string(ids.type) or pa.types.is_large_string(ids.type)):
        raise ValueError("Таблица должна хранить Gaia source_id целыми числами или текстом.")
    if ids.null_count:
        raise ValueError("В таблице есть строки без Gaia source_id.")
    index = pd.Index(pc.cast(ids, pa.int64()).to_numpy(), name="source_id")
    if index.has_duplicates or (len(index) and index.min() <= 0):
        raise ValueError("В таблице есть повторяющиеся или недопустимые Gaia source_id.")
    probability = pc.cast(table["p_member"], pa.float64()).to_numpy()
    valid = pd.Series(probability).between(0, 1) | pd.isna(probability)
    if not valid.all():
        raise ValueError("Вероятности членства должны лежать в диапазоне от 0 до 1.")
    return pd.DataFrame({f"p_{side}": probability, f"category_{side}": pd.Categorical(table["category"].to_pandas())},
                        index=index)


def compare_memberships(first: Path, second: Path) -> Comparison:
    stars = read_membership(first, "first").merge(read_membership(second, "second"),
                                               left_index=True, right_index=True, how="outer", indicator="presence")
    presence = stars["presence"].value_counts()
    common = int(presence["both"])
    stars["delta_pp"] = 100 * (stars["p_second"] - stars["p_first"])
    categories = stars[["category_first", "category_second"]]
    stars["changed"] = categories.notna().all(axis=1) & categories["category_first"].astype(object).ne(
        categories["category_second"].astype(object))
    transitions = categories.loc[stars["changed"]].groupby(list(categories), observed=True).size().sort_values(ascending=False)
    scored_in_both = int(stars["delta_pp"].count())
    stars = stars.sort_values("delta_pp", key=abs, ascending=False, kind="stable")
    return Comparison(stars, common, int(presence["left_only"]), int(presence["right_only"]), scored_in_both, transitions)
