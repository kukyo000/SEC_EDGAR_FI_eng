import re
import time
from dataclasses import dataclass

from groq import Groq

from src.config import config
from src.logging_setup import get_logger
from src.text_to_sql.organizer import PromptBundle

# Run verification via: python -m src.text_to_sql.generator

logger = get_logger(__name__)

DEFAULT_MODEL = "openai/gpt-oss-120b"
DEFAULT_MAX_COMPLETION_TOKENS = 512

_FENCE_RE = re.compile(r"```(?:sql)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)
_SQL_START_RE = re.compile(r"\b(WITH|SELECT)\b", re.IGNORECASE)
# everything up to the first ';' that is not inside a quoted string (always matches, maybe empty)
_FIRST_STMT_RE = re.compile(r"""(?:'[^']*'|"[^"]*"|[^;'"])*""")


@dataclass(frozen=True)
class GenerationResult:
    """Structured output returned by GroqSQLGenerator for execution and benchmarking."""

    sql: str
    raw_response: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    example_ids: list[str]


def clean_sql_output(raw_text: str) -> str:
    """Isolate one executable SQL statement from LLM output (fences, preamble, trailing commentary)."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("LLM returned an empty response.")
    if m := _FENCE_RE.search(text):
        text = m.group(1)
    if m := _SQL_START_RE.search(text):  # also drops "SQL:" labels and prose before the query
        text = text[m.start():]
    return _FIRST_STMT_RE.match(text).group().strip() + ";"


class GroqSQLGenerator:
    """Sends organized prompts to Groq under `config.groq_rate_limit` pacing and returns cleaned SQL."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        max_completion_tokens: int = DEFAULT_MAX_COMPLETION_TOKENS,
        temperature: float = 0.0,
        max_retries: int = 4,
        timeout_sec: float = 45.0,
        api_key: str | None = None,
    ) -> None:
        key = (api_key if api_key is not None else config.api_key).strip()
        if not key:
            raise ValueError("GROQ_API_KEY is missing or blank. Add GROQ_API_KEY to your .env file.")
        self.model = model
        self.max_completion_tokens = max_completion_tokens
        self.temperature = temperature
        self._rate_limit_key = key
        # The SDK already retries 429 (honouring retry-after), 5xx and timeouts with backoff
        self.client = Groq(api_key=key, timeout=timeout_sec, max_retries=max_retries)

    def generate(self, bundle: PromptBundle) -> GenerationResult:
        """Wait for RPM/TPM capacity, call Groq, return cleaned SQL plus token/latency telemetry."""
        config.groq_rate_limit.acquire(
            estimated_tokens=bundle.estimated_tokens + self.max_completion_tokens,
            item_key=self._rate_limit_key,
            blocking=True,
        )
        t0 = time.perf_counter()
        completion = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": bundle.system_prompt},
                {"role": "user", "content": bundle.user_prompt},
            ],
            temperature=self.temperature,
            max_tokens=self.max_completion_tokens,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        raw = (completion.choices[0].message.content or "").strip()
        usage = completion.usage
        logger.info(
            "Generated SQL via %s in %.0f ms (tokens: prompt=%d, completion=%d, examples=%d).",
            self.model, latency_ms, usage.prompt_tokens, usage.completion_tokens,
            bundle.num_examples_included,
        )
        return GenerationResult(
            sql=clean_sql_output(raw),
            raw_response=raw,
            model=self.model,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            latency_ms=latency_ms,
            example_ids=list(bundle.example_ids),
        )


if __name__ == "__main__":
    # Live DAIL-SQL Stage 1 -> Stage 2 check on one held-out SEC question
    from src.text_to_sql.example_pool import load_sec_eval_questions, load_sec_example_pool
    from src.text_to_sql.masker import QuestionMasker
    from src.text_to_sql.organizer import DAILOrganizer, load_sec_schema
    from src.text_to_sql.selector import DAILSelector

    schema = load_sec_schema()
    selector = DAILSelector(load_sec_example_pool(), masker=QuestionMasker())
    organizer = DAILOrganizer()
    generator = GroqSQLGenerator()

    target = load_sec_eval_questions()[4]  # Costco net income & free cash flow (2021..2024)
    print(f"Target Question: {target.question}\n")

    stage1 = generator.generate(organizer.build_zero_shot(target.question, schema, domain="sec"))
    print(f"[Stage 1 - Preliminary SQL] ({stage1.latency_ms} ms, {stage1.total_tokens} tokens)\n  {stage1.sql}\n")

    selected = selector.select(question=target.question, preliminary_sql=stage1.sql, top_k=5, domain="sec")
    stage2 = generator.generate(organizer.build_few_shot(target.question, schema, selected, domain="sec"))
    print(f"[Stage 2 - DAIL-SQL] ({stage2.latency_ms} ms, {stage2.total_tokens} tokens, examples={stage2.example_ids})\n  {stage2.sql}\n")
    print(f"[Gold Reference SQL]\n  {target.sql}")