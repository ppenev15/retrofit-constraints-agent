import psycopg

from retrofit_agent.config import DATABASE_URL, secret


def have_llm() -> bool:
    return secret("OPENROUTER_API_KEY") is not None


def address_of(uprn: int) -> str:
    with psycopg.connect(DATABASE_URL) as c:
        row = c.execute("SELECT address FROM src.home WHERE uprn = %s", (uprn,)).fetchone()
    return f"{row[0]}, Oxford" if row else f"UPRN {uprn}"
