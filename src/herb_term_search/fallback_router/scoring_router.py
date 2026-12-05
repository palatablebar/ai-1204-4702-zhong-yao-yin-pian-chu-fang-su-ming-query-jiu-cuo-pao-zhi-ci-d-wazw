"""数值稳定 LogSumExp/Softmax 候选打分与空候选/空正样本安全退化引擎（TRAP-31、TRAP-43）。"""

from __future__ import annotations

import math
from typing import Sequence

from herb_term_search.dosage_parser.contracts import BeamCandidate
from herb_term_search.fallback_router.contracts import (
    RetrievalEvalMetrics,
    ScoredHerbCandidate,
)


def stable_logsumexp(logits: Sequence[float]) -> float:
    """最大值平移 LogSumExp，避免极端正/负 Logits 上溢或下溢产生 NaN/Inf（TRAP-31）。"""
    if not logits:
        return float("-inf")
    cleaned: list[float] = []
    for val in logits:
        fval = float(val)
        if math.isnan(fval) or math.isinf(fval):
            raise ValueError(f"Non-finite logit rejected: {val}")
        cleaned.append(fval)
    max_val = max(cleaned)
    sum_exp = 0.0
    for val in cleaned:
        diff = val - max_val
        if diff > -745.0:
            sum_exp += math.exp(diff)
    if sum_exp <= 0.0:
        return max_val
    return max_val + math.log(sum_exp)


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """数值稳定 Softmax：支持任意量级有限 Logits（如 ±1e6），保证和为 1 且无 NaN/Inf（TRAP-31）。"""
    if not logits:
        return []
    if not math.isfinite(temperature) or temperature <= 0.0:
        raise ValueError(f"Temperature must be positive finite, got {temperature}")
    scaled = [float(x) / temperature for x in logits]
    lse = stable_logsumexp(scaled)
    probs: list[float] = []
    for val in scaled:
        diff = val - lse
        prob = math.exp(diff) if diff > -745.0 else 0.0
        probs.append(prob)
    total = sum(probs)
    if total <= 0.0 or not math.isfinite(total):
        uniform = 1.0 / float(len(probs))
        return [uniform for _ in probs]
    return [p / total for p in probs]


def shannon_entropy(probs: Sequence[float]) -> float:
    if not probs:
        return 0.0
    entropy = 0.0
    for p in probs:
        if p > 1e-15 and math.isfinite(p):
            entropy -= p * math.log(p)
    return max(0.0, entropy)


def evaluate_retrieval_metrics(
    predicted_canonicals: Sequence[str],
    gold_positives: Sequence[str],
) -> RetrievalEvalMetrics:
    """防 0/0 崩溃的检索指标计算器：显式处理空正样本集与空候选集（TRAP-43）。"""
    pred_list = [p for p in predicted_canonicals if p]
    gold_set = {g for g in gold_positives if g}
    pred_count = len(pred_list)
    pos_count = len(gold_set)

    if pred_count == 0 and pos_count == 0:
        return RetrievalEvalMetrics(
            status="EMPTY_BOTH",
            precision=0.0,
            recall=0.0,
            f1=0.0,
            mrr=0.0,
            hit_count=0,
            predicted_count=0,
            positive_count=0,
            detail="候选集与正样本集均为空，避免 0/0 运算并安全退化",
        )
    if pos_count == 0:
        return RetrievalEvalMetrics(
            status="NO_POSITIVES",
            precision=0.0,
            recall=0.0,
            f1=0.0,
            mrr=0.0,
            hit_count=0,
            predicted_count=pred_count,
            positive_count=0,
            detail="正样本集为空（如无命中或禁用拦截场景），Recall/F1 置零并附显式状态码",
        )
    if pred_count == 0:
        return RetrievalEvalMetrics(
            status="EMPTY_PREDICTIONS",
            precision=0.0,
            recall=0.0,
            f1=0.0,
            mrr=0.0,
            hit_count=0,
            predicted_count=0,
            positive_count=pos_count,
            detail="未召回任何合法饮片候选，Precision/F1 置零并触发退化状态",
        )

    unique_preds = list(dict.fromkeys(pred_list))
    hits = [item for item in unique_preds if item in gold_set]
    hit_count = len(hits)
    precision = hit_count / float(len(unique_preds))
    recall = hit_count / float(pos_count)
    denom = precision + recall
    f1 = (2.0 * precision * recall / denom) if denom > 0.0 else 0.0

    mrr = 0.0
    for rank, item in enumerate(unique_preds, 1):
        if item in gold_set:
            mrr = 1.0 / float(rank)
            break

    return RetrievalEvalMetrics(
        status="OK",
        precision=precision,
        recall=recall,
        f1=f1,
        mrr=mrr,
        hit_count=hit_count,
        predicted_count=len(unique_preds),
        positive_count=pos_count,
        detail="评测指标计算完成",
    )


class StableCandidateScorer:
    """将束搜索候选归一化得分转化为稳定概率分布并执行置信度退化判断。"""

    def __init__(
        self,
        temperature: float = 1.0,
        min_confidence: float = 0.35,
    ) -> None:
        self.temperature = temperature
        self.min_confidence = min_confidence

    def score_candidates(
        self,
        candidates: Sequence[BeamCandidate],
    ) -> tuple[tuple[ScoredHerbCandidate, ...], float, float]:
        if not candidates:
            return (), 0.0, 0.0
        logits = [cand.normalized_score for cand in candidates]
        probs = stable_softmax(logits, temperature=self.temperature)
        scored = tuple(
            ScoredHerbCandidate(
                canonical_herb=cand.canonical_herb,
                herb_code=cand.herb_code,
                processing_method=cand.processing_method,
                matched_term=cand.matched_term,
                raw_logit=cand.raw_logit,
                normalized_score=cand.normalized_score,
                probability=prob,
                method_corrected=cand.method_corrected,
                edit_distance=cand.edit_distance,
            )
            for cand, prob in zip(candidates, probs)
        )
        top_conf = scored[0].probability
        ent = shannon_entropy(probs)
        return scored, top_conf, ent

    def classify_route_status(
        self,
        core_text: str,
        scored: Sequence[ScoredHerbCandidate],
        top_confidence: float,
    ) -> str:
        if not core_text.strip():
            return "ROUTE_DEGRADED_EMPTY_QUERY"
        if not scored:
            return "ROUTE_DEGRADED_NO_MATCH"
        if top_confidence < self.min_confidence:
            return "ROUTE_DEGRADED_LOW_CONFIDENCE"
        return "ROUTE_OK"
