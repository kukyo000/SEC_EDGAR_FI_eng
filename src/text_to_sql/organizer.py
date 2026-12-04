from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from src.config import config
from src.logging_setup import get_logger
from src.text_to_sql.example_pool import ExampleItem
from src.text_to_sql.selector import ScoredExample

# Run verification via: python -m src.text_to_sql.organizer

logger = get_logger(__name__)

# Leave ~1,500 tokens of headroom out of Groq's 6,000 TPM limit for completion + buffer
DEFAULT_MAX_PROMPT_TOKENS = 4500

DIALECT_RULES = {
    "sec": (
        "Target SQL dialect: DuckDB.\n"
        "- Always qualify table names with the `marts.` schema prefix (e.g., `marts.fct_income_statement`).\n"
        "- Use exact allowed string values and column names shown in the schema comments.\n"
        "- Use NULLIF(..., 0) when dividing to avoid division-by-zero errors."
    ),
    "spider": (
        "Target SQL dialect: SQLite.\n"
        "- Use only the exact table and column names defined in the CREATE TABLE schema.\n"
        "- Do not invent schema prefixes; reference table names directly."
    ),
}

SYSTEM_PROMPT = (
    "You are an expert SQL engineer. Convert the user's natural-language question into a single, "
    "executable read-only SQL query based strictly on the provided database schema.\n"
    "{dialect}\n"
    "Output rules:\n"
    "- Output ONLY the raw SQL query ending with a semicolon.\n"
    "- Do NOT include markdown code fences (```sql), explanations, comments, or introductory text.\n"
    "- Only generate read-only SELECT or WITH queries."
)


@dataclass(frozen=True)
class PromptBundle:
    """Complete organized prompt payload ready for Generator (Groq) and rate limiting."""

    system_prompt: str
    user_prompt: str
    estimated_tokens: int
    num_examples_included: int
    example_ids: list[str]

    @property
    def full_text(self) -> str:
        return f"[SYSTEM]\n{self.system_prompt}\n\n[USER]\n{self.user_prompt}"


def estimate_tokens(text: str) -> int:
    """Conservative estimate (~4 chars/token); slightly high so we stay under Groq's TPM window."""
    return len(text) // 4 + 1


def load_sec_schema(schema_path: Path | None = None) -> str:
    """Load the SEC DuckDB DDL from prompts/sec_schema.sql (generate it with schema_builder)."""
    prompts_dir = Path(getattr(config, "PROMPTS_DIR", config.project_root / "prompts"))
    return (Path(schema_path) if schema_path else prompts_dir / "sec_schema.sql").read_text(encoding="utf-8").strip()


class DAILOrganizer:
    """DAIL-SQL prompt organizer (DAIL_O): schema DDL + demonstration pairs + target question, token-budgeted."""

    def __init__(self, max_prompt_tokens: int = DEFAULT_MAX_PROMPT_TOKENS) -> None:
        self.max_prompt_tokens = max_prompt_tokens

    def build_prompt(
        self,
        question: str,
        schema_sql: str,
        examples: Sequence[ExampleItem | ScoredExample] | None = None,
        domain: str = "sec",
    ) -> PromptBundle:
        """Assemble the prompt, dropping the lowest-ranked examples until it fits the token budget."""
        if not question.strip() or not schema_sql.strip():
            raise ValueError("Question and schema cannot be empty.")

        system = SYSTEM_PROMPT.format(dialect=DIALECT_RULES[domain])
        shots = [e.item if isinstance(e, ScoredExample) else e for e in examples or []]

        while True:
            parts = ["/* Database Schema */", schema_sql.strip()]
            if shots:
                demos = (f"-- Question: {e.question.strip()}\n{e.sql.strip().rstrip(';')};" for e in shots)
                parts.append("/* Examples */\n" + "\n\n".join(demos))
            parts.append(f"/* Target Question */\n-- Question: {question.strip()}\n-- SQL:")
            user = "\n\n".join(parts)

            tokens = estimate_tokens(system) + estimate_tokens(user)
            if tokens <= self.max_prompt_tokens or not shots:
                break
            logger.warning("Prompt ~%d tokens (> %d); dropped example '%s'.", tokens, self.max_prompt_tokens, shots.pop().id)

        if tokens > self.max_prompt_tokens:
            logger.warning("Prompt with 0 examples still ~%d tokens (budget=%d).", tokens, self.max_prompt_tokens)
        return PromptBundle(system, user, tokens, len(shots), [e.id for e in shots])

    def build_zero_shot(self, question: str, schema_sql: str, domain: str = "sec") -> PromptBundle:
        """Zero-shot prompt (baseline and Stage-1 preliminary SQL)."""
        return self.build_prompt(question, schema_sql, None, domain)

    def build_few_shot(
        self, question: str, schema_sql: str, examples: Sequence[ExampleItem | ScoredExample], domain: str = "sec"
    ) -> PromptBundle:
        """Demonstration-augmented prompt (DAIL-SQL Stage 2 or Random Few-Shot)."""
        return self.build_prompt(question, schema_sql, examples, domain)


if __name__ == "__main__":
    from src.text_to_sql.example_pool import load_sec_eval_questions, load_sec_example_pool, load_spider_pool
    from src.text_to_sql.masker import QuestionMasker
    from src.text_to_sql.selector import DAILSelector
    from src.text_to_sql.spider_schema_builder import build_spider_schema

    organizer = DAILOrganizer()

    schema = load_sec_schema()
    target = load_sec_eval_questions()[4]  # Costco multi-year net income & FCF query
    selected = DAILSelector(load_sec_example_pool(), masker=QuestionMasker()).select(
        question=target.question, preliminary_sql=target.sql, top_k=5, domain="sec"
    )
    zero = organizer.build_zero_shot(target.question, schema)
    dail = organizer.build_few_shot(target.question, schema, selected)
    print(f"Zero-shot tokens: {zero.estimated_tokens} (examples={zero.num_examples_included})")
    print(f"DAIL-SQL tokens : {dail.estimated_tokens} (examples={dail.num_examples_included}, ids={dail.example_ids})")
    print("\n" + dail.user_prompt[-1200:])

    sp = load_spider_pool("dev_subset")[0]
    sp_bundle = organizer.build_zero_shot(sp.question, build_spider_schema(sp.db_id), domain="spider")
    print(f"\nSpider [{sp.db_id}] zero-shot tokens: {sp_bundle.estimated_tokens}")