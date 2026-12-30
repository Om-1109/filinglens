"""Check the rows of every stored filing with SQL. Exit code 1 if a rule is broken.

uv run python scripts/check_index.py
"""

import sys

from sqlalchemy import create_engine, text

from filinglens.config import Settings

# What every filing must have none of.
FAULTS = {
    "pages missing or too many": """
        SELECT count(*) FROM documents d
        WHERE d.id = :id AND d.page_count IS DISTINCT FROM
            (SELECT count(*) FROM document_pages p WHERE p.document_id = d.id)""",
    "chunks that differ from their place in the page": """
        SELECT count(*) FROM chunks c JOIN document_pages p USING (document_id, page_no)
        WHERE document_id = :id
            AND substr(p.text, char_start + 1, char_end - char_start) <> content""",
    "chunks over 450 tokens": """
        SELECT count(*) FROM chunks WHERE document_id = :id AND token_count > 450""",
    "chunks that overlap": """
        SELECT count(*) FROM chunks a JOIN chunks b USING (document_id, page_no)
        WHERE document_id = :id AND a.chunk_index < b.chunk_index AND a.char_end > b.char_start""",
    "vectors without 384 dimensions or length 1": """
        SELECT count(*) FROM chunks WHERE document_id = :id
            AND (vector_dims(embedding) <> 384 OR abs(vector_norm(embedding) - 1) > 0.0001)""",
    "numbers in the chunk order that are missing": """
        SELECT coalesce(max(chunk_index) + 1 - count(*), 0) FROM chunks WHERE document_id = :id""",
    "tables without a chunk, though they have text": """
        SELECT count(*) FROM extracted_tables t WHERE document_id = :id
            AND NOT EXISTS (SELECT FROM chunks c WHERE c.table_id = t.id)
            AND EXISTS (SELECT FROM jsonb_array_elements(cells) c WHERE c ->> 'text' ~ '\\w')""",
    "pages whose text is not all in their chunks": """
        SELECT count(*) FROM document_pages p WHERE document_id = :id
            AND regexp_replace(text, '\\s', '', 'g') <> (
                SELECT coalesce(string_agg(
                    regexp_replace(content, '\\s', '', 'g'), '' ORDER BY chunk_index), '')
                FROM chunks c WHERE c.document_id = p.document_id AND c.page_no = p.page_no)""",
    "values that differ from their cell": """
        SELECT count(*) FROM table_values v JOIN extracted_tables t ON t.id = v.table_id
        WHERE document_id = :id AND NOT cells @> jsonb_build_array(
            jsonb_build_object('row', row_index, 'col', col_index, 'text', raw_value))""",
}

COUNTS = """
    SELECT page_count,
        (SELECT count(*) FROM extracted_tables t WHERE t.document_id = d.id) AS tables,
        (SELECT count(*) FROM extracted_tables t JOIN table_values v ON v.table_id = t.id
            WHERE t.document_id = d.id) AS values,
        (SELECT count(*) FROM chunks c WHERE c.document_id = d.id) AS chunks,
        (SELECT coalesce(max(token_count), 0) FROM chunks c WHERE c.document_id = d.id)
            AS most_tokens
    FROM documents d WHERE d.id = :id"""


def main() -> int:
    url = Settings().database_url
    if url is None:
        raise SystemExit("FILINGLENS_DATABASE_URL is not set")
    broken = 0
    with create_engine(url).connect() as connection:
        stored = connection.execute(
            text("SELECT id, doc_key FROM documents WHERE indexed_at IS NOT NULL ORDER BY doc_key")
        ).all()
        for document_id, doc_key in stored:
            counts = connection.execute(text(COUNTS), {"id": document_id}).mappings().one()
            print(f"{doc_key}: " + ", ".join(f"{name} {n:,}" for name, n in counts.items()))
            for fault, statement in FAULTS.items():
                found = connection.execute(text(statement), {"id": document_id}).scalar_one()
                print(f"  {found} {fault}")
                broken += found
    print(f"{len(stored)} filings, {broken} faults")
    return 1 if broken or not stored else 0


if __name__ == "__main__":
    sys.exit(main())
