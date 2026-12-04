import math
import re
from collections import Counter
from dataclasses import dataclass

import numpy as np

from src.logging_setup import get_logger
from src.text_to_sql.example_pool import ExampleItem
from src.text_to_sql.masker import QuestionMasker

# Run verification via: python -m src.text_to_sql.selector

logger = get_logger(__name__)

# Keywords, functions and literal markers kept as-is in the skeleton; every other identifier becomes COL
SQL_STRUCTURAL_TOKENS = frozenset("""
    SELECT DISTINCT FROM JOIN INNER LEFT RIGHT FULL OUTER CROSS ON USING WHERE AND OR NOT IN BETWEEN
    LIKE ILIKE IS NULL TRUE FALSE GROUP BY HAVING ORDER ASC DESC LIMIT OFFSET UNION INTERSECT EXCEPT
    ALL WITH AS CASE WHEN THEN ELSE END OVER PARTITION FILTER EXISTS ANY SOME CAST EXTRACT
    COUNT SUM AVG MIN MAX MEDIAN ROUND ABS COALESCE NULLIF LAG LEAD ROW_NUMBER RANK DENSE_RANK
    POWER SQRT LOWER UPPER LENGTH SUBSTR SUBSTRING VALUE NUM
""".split())

# Comments and quoted strings in one pass, so '--' inside a string is not mistaken for a comment
_NOISE_RE = re.compile(r"/\*.*?\*/|--[^\n]*|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", re.DOTALL)
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
# A dotted name like marts.fct_income_statement.revenue is one token
_SQL_TOKEN_RE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*|!=|<>|<=|>=|[=<>+\-*/(),.]")
_Q_TOKEN_RE = re.compile(r"\[[A-Z_]+\]|[a-z0-9]+")


def extract_sql_skeleton(sql: str) -> str:
    """Reduce SQL to its structure: identifiers -> COL, strings -> VALUE, numbers -> NUM."""
    text = _NOISE_RE.sub(lambda m: " VALUE " if m.group()[0] in "'\"" else " ", sql)
    text = _NUMBER_RE.sub(" NUM ", text)
    out: list[str] = []
    for tok in _SQL_TOKEN_RE.findall(text):
        if tok.upper() in SQL_STRUCTURAL_TOKENS:
            out.append(tok.upper())
        elif tok[0] in "!=<>+-*/(),.":
            out.append(tok)
        elif not out or out[-1] != "COL":  # collapse runs like `col alias`
            out.append("COL")
    return " ".join(out)


def _skeleton_ngrams(skeleton: str) -> set:
    t = skeleton.split()
    return set(t) | set(zip(t, t[1:]))


def compute_sql_skeleton_similarity(skel_a: str, skel_b: str) -> float:
    """Jaccard similarity over unigram + bigram tokens of two SQL skeletons."""
    a, b = _skeleton_ngrams(skel_a), _skeleton_ngrams(skel_b)
    return len(a & b) / len(a | b) if a and b else 0.0


def _tokenize(masked_text: str) -> list[str]:
    """Unigrams + bigrams of a masked question, placeholders like [COMPANY] kept intact."""
    t = _Q_TOKEN_RE.findall(masked_text)
    return t + [f"{a}_{b}" for a, b in zip(t, t[1:])]


class _MaskedQuestionIndex:
    """Small TF-IDF index (sublinear TF, L2-normalized) for cosine similarity over masked questions."""

    def __init__(self, masked_questions: list[str]) -> None:
        docs = [_tokenize(q) for q in masked_questions]
        df = Counter(t for d in docs for t in set(d))
        self.vocab = {t: i for i, t in enumerate(df)}
        self.idf = {t: math.log((1 + len(docs)) / (1 + n)) + 1 for t, n in df.items()}
        self.matrix = np.zeros((len(docs), len(df)), dtype=np.float32)
        for row, d in enumerate(docs):
            self.matrix[row] = self._vec(d)

    def _vec(self, tokens: list[str]) -> np.ndarray:
        v = np.zeros(len(self.vocab), dtype=np.float32)
        for tok, n in Counter(tokens).items():
            if tok in self.vocab:  # query words unseen in the pool are ignored
                v[self.vocab[tok]] = (1 + math.log(n)) * self.idf[tok]
        norm = np.linalg.norm(v)
        return v / norm if norm else v

    def query(self, masked_question: str) -> np.ndarray:
        """Cosine similarity of the question against every indexed document."""
        return self.matrix @ self._vec(_tokenize(masked_question))


@dataclass
class ScoredExample:
    """Candidate pool example paired with its DAIL_S similarity breakdown."""

    item: ExampleItem
    combined_score: float
    question_sim: float
    sql_sim: float


class DAILSelector:
    """DAIL-SQL example selector (DAIL_S): ranks pool examples by masked-question + SQL-skeleton similarity."""

    def __init__(
        self,
        pool_items: list[ExampleItem],
        masker: QuestionMasker | None = None,
        q_weight: float = 0.5,
        sql_weight: float = 0.5,
        min_q_sim: float = 0.10,
        min_sql_sim: float = 0.10,
    ) -> None:
        if not pool_items:
            raise ValueError("DAILSelector requires a non-empty list of pool_items.")
        self.masker = masker or QuestionMasker()
        self.q_weight, self.sql_weight = q_weight, sql_weight
        self.min_q_sim, self.min_sql_sim = min_q_sim, min_sql_sim
        self.pool = list(pool_items)

        for item in self.pool:  # fill in anything not precomputed
            item.masked_question = item.masked_question or self.masker.mask_question(
                item.question, domain=item.domain, db_id=item.db_id
            )
            item.sql_skeleton = item.sql_skeleton or extract_sql_skeleton(item.sql)

        self._q_index = _MaskedQuestionIndex([item.masked_question for item in self.pool])
        logger.info("Initialized DAILSelector with %d pool items.", len(self.pool))

    def select(
        self,
        question: str,
        preliminary_sql: str | None = None,
        top_k: int = 5,
        domain: str = "sec",
        db_id: str = "sec_edgar",
        exclude_ids: set[str] | None = None,
    ) -> list[ScoredExample]:
        """
        Top-k most similar pool examples. With `preliminary_sql`, scores combine question and
        SQL-skeleton similarity; without it, question similarity alone.
        """
        if top_k <= 0:
            return []
        q_scores = self._q_index.query(self.masker.mask_question(question, domain=domain, db_id=db_id))
        use_sql = bool(preliminary_sql and preliminary_sql.strip())
        target_skel = extract_sql_skeleton(preliminary_sql) if use_sql else ""

        scored = []
        for idx, item in enumerate(self.pool):
            if item.id in (exclude_ids or ()):
                continue
            q = float(q_scores[idx])
            s = compute_sql_skeleton_similarity(target_skel, item.sql_skeleton) if use_sql else 0.0
            combined = self.q_weight * q + self.sql_weight * s if use_sql else q
            scored.append(ScoredExample(item, round(combined, 4), round(q, 4), round(s, 4)))

        def rank(x: ScoredExample):
            # Examples passing both thresholds come first; the rest only backfill if fewer than top_k pass
            passed = not use_sql or (x.question_sim >= self.min_q_sim and x.sql_sim >= self.min_sql_sim)
            return (passed, x.combined_score, x.sql_sim, x.question_sim)

        return sorted(scored, key=rank, reverse=True)[:top_k]

    def select_examples(self, *args, **kwargs) -> list[ExampleItem]:
        """Same as `select` but returns plain ExampleItem objects in ranked order."""
        return [hit.item for hit in self.select(*args, **kwargs)]


if __name__ == "__main__":
    from src.text_to_sql.example_pool import load_sec_eval_questions, load_sec_example_pool, load_spider_pool

    masker = QuestionMasker()

    sec_selector = DAILSelector(load_sec_example_pool(), masker=masker)
    sec_eval = load_sec_eval_questions()
    print("=== SEC DAIL_S Selection Demo ===")
    for q in (sec_eval[0], sec_eval[4], sec_eval[17]):
        first_guess = re.sub(r"'[^']*'", "'TICKER'", q.sql)  # rough first-guess SQL
        print(f"\nTarget [{q.id}]: {q.question}")
        for rank, h in enumerate(sec_selector.select(q.question, first_guess, top_k=3), 1):
            print(f"  #{rank} [{h.item.id}] score={h.combined_score:.3f} "
                  f"(q={h.question_sim:.3f}, sql={h.sql_sim:.3f}) -> {h.item.question}")

    spider_selector = DAILSelector(load_spider_pool("train"), masker=masker)
    dev = load_spider_pool("dev_subset")[0]
    print(f"\n=== Spider Demo ===\nTarget [{dev.id} | db={dev.db_id}]: {dev.question}")
    for rank, h in enumerate(
        spider_selector.select(dev.question, dev.sql, top_k=3, domain="spider", db_id=dev.db_id), 1
    ):
        print(f"  #{rank} [{h.item.id} | db={h.item.db_id}] score={h.combined_score:.3f} "
              f"(q={h.question_sim:.3f}, sql={h.sql_sim:.3f}) -> {h.item.question}")