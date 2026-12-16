"""Archive tracking and bounded chart lookups."""

from alembic import op

revision = "f002"
down_revision = "f001"


def upgrade():
    op.execute("""
    CREATE TABLE fleet_archives(
      lab int PRIMARY KEY REFERENCES laboratories, fingerprint char(64) UNIQUE NOT NULL,
      counts jsonb NOT NULL, imported_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX fleet_electrical_seq ON electrical_samples(session_id, sequence);
    CREATE INDEX fleet_thermal_seq ON temperature_samples(session_id, sequence);
    """)


def downgrade():
    op.execute("DROP INDEX fleet_electrical_seq, fleet_thermal_seq; DROP TABLE fleet_archives")
