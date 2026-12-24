"""Prompt diff: comparisons and the outputs they are based on, visible only to their organization."""

from alembic import op

revision = "prompt_diff_01"
down_revision = "0001"

TABLES = ("prompt_diff_comparisons", "prompt_diff_samples")


def upgrade() -> None:
    op.execute("""
    CREATE TABLE prompt_diff_comparisons (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        name text NOT NULL,
        kind text NOT NULL CHECK (kind IN ('text', 'recorded', 'generated')),
        judge boolean NOT NULL,
        old_prompt text,
        new_prompt text,
        default_assertions jsonb NOT NULL,
        cases jsonb NOT NULL,
        characters bigint NOT NULL,
        redacted int NOT NULL,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        step int NOT NULL DEFAULT 1,
        error text,
        result jsonb,
        regressed int NOT NULL DEFAULT 0,
        fixed int NOT NULL DEFAULT 0,
        undecided int NOT NULL DEFAULT 0,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON prompt_diff_comparisons (org_id, id DESC);
    CREATE TABLE prompt_diff_samples (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        comparison_id uuid NOT NULL REFERENCES prompt_diff_comparisons ON DELETE CASCADE,
        side text NOT NULL CHECK (side IN ('old', 'new')),
        case_number int NOT NULL,
        number int NOT NULL,
        output text,
        error text,
        verdicts jsonb NOT NULL DEFAULT '[]',
        judge_error text,
        done boolean NOT NULL,
        UNIQUE (comparison_id, case_number, number, side)
    );
    CREATE INDEX ON prompt_diff_samples (org_id);
    CREATE INDEX ON prompt_diff_samples (comparison_id, id) WHERE NOT done;
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON {table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(reversed(TABLES))}")
