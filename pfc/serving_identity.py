"""Comparison only. Portion identity and estimated serving weight are independent."""

from copy import deepcopy

from domain import obj, require
from intake import dump
from meal_batch import PROMPT_GROUP, series_body

CUES = ("outline", "surface", "pattern")
RELATIONS = ("same", "different", "unknown")
VIEWS = ("whole", "partial", "unknown")
IDENTITY = obj(
    {
        **{k: {"type": "string", "enum": list(RELATIONS)} for k in CUES},
        "view": {"type": "string", "enum": list(VIEWS)},
    }
)
INSTRUCTIONS = """
個体の同一性と重さの不確かさを分ける。同じ料理・卓上・包み・時間の近さだけで同一個体としない。
同種の追加分は初出扱いにせず、直前とは限らない同じ料理の写真をpriorにする。同じ料理は名前と単位を統一する。個体ごとに位置や向きを揃え、固定された特徴だけを見る。
identityは輪郭・切り口(outline)、焼き目・表面の模様(surface)、具の固定配置(pattern)を独立に比較。
同じ特徴を二重に数えない。比較不能、隠れた所、動いた具、食べかけによる変化はunknown。
両方の全体が見える場合はview=whole、欠けや一部のみはpartial。初出は全項目unknown。
独立した違いが2つ以上で一致する特徴がなければdistinct。重量だけ不明ならdistinctのままdoubt=quantity。
同じ個体の再撮影はsame、迷えばpossible。"""


def comparison_body(cfg, images):
    text = PROMPT_GROUP + INSTRUCTIONS
    body = series_body(
        cfg, [{"type": "input_text", "text": text}, *images], len(images)
    )
    fmt = body["text"]["format"]
    schema = deepcopy(fmt["schema"])
    dish = schema["properties"]["photos"]["items"]["properties"]["dishes"]["items"]
    dish["properties"]["identity"] = IDENTITY
    dish["required"].append("identity")
    require(len(dump([text, schema]).encode()) < 6000, "prompt_size")
    fmt.update(name="meal_comparison", schema=schema)
    return body


def reconcile(kind, identity, prior, *, unique_prior, seen_before):
    """Unclear or contradictory evidence cannot promote a possible retake."""
    require(
        isinstance(identity, dict)
        and set(identity) == set(IDENTITY["required"])
        and all(identity[k] in RELATIONS for k in CUES)
        and identity["view"] in VIEWS,
        "meal_identity",
    )
    different = sum(identity[k] == "different" for k in CUES)
    same = sum(identity[k] == "same" for k in CUES)
    evidence = {"appearance": kind, "prior": prior, "identity": identity}
    if kind == "new":
        # Initial views sometimes describe framing. Never use that as identity evidence.
        if seen_before or different or same:
            return "possible", evidence
        return kind, evidence
    if unique_prior and identity["view"] == "whole":
        if kind == "distinct" and different >= 2 and not same:
            return kind, evidence
        if kind == "same" and same >= 2 and not different:
            return kind, evidence
    return "possible", evidence
