"""Server-only schema. The portable database keeps its own revision."""

from alembic import op

revision = "f001"
down_revision = None


def upgrade():
    op.execute("""
    CREATE TABLE laboratories (
      id serial PRIMARY KEY, name varchar(100) NOT NULL UNIQUE
    );
    CREATE TABLE lab_access (
      lab int REFERENCES laboratories NOT NULL, member int REFERENCES users NOT NULL,
      PRIMARY KEY(lab, member)
    );
    CREATE TABLE agents (
      id uuid PRIMARY KEY, lab int REFERENCES laboratories NOT NULL,
      device int UNIQUE NOT NULL REFERENCES devices,
      credential char(64) UNIQUE, last_seen timestamptz, last_sync timestamptz,
      status jsonb NOT NULL DEFAULT '{}', current_run int UNIQUE REFERENCES measurement_sessions,
      desired text NOT NULL DEFAULT 'idle', generation int NOT NULL DEFAULT 0
    );
    CREATE TABLE fleet_runs (
      session_id int PRIMARY KEY REFERENCES measurement_sessions,
      agent uuid NOT NULL REFERENCES agents, last_seq int NOT NULL DEFAULT 0
    );
    CREATE TABLE fleet_receipts (
      run int REFERENCES fleet_runs, seq int NOT NULL, digest char(64) NOT NULL,
      PRIMARY KEY(run, seq)
    );
    CREATE TABLE fleet_audit (
      id bigserial PRIMARY KEY, lab int NOT NULL REFERENCES laboratories,
      actor varchar(64) NOT NULL, action varchar(100) NOT NULL,
      happened_at timestamptz NOT NULL DEFAULT now(), run int REFERENCES fleet_runs
    );
    CREATE INDEX fleet_audit_lab ON fleet_audit(lab, id);
    CREATE INDEX fleet_runs_agent ON fleet_runs(agent, session_id);
    """)


def downgrade():
    op.execute(
        "DROP TABLE fleet_audit, fleet_receipts, fleet_runs, agents, lab_access, laboratories"
    )
