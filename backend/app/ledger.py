"""Synthetic payment provider has its own durable record and independent read path."""
from uuid import uuid4
from .storage import transaction

class FixtureLedger:
    def __init__(self, path):
        self.path = path

    def create(self, action):
        provider_id = "fx_" + uuid4().hex
        with transaction(self.path, write=True) as db:
            db.execute("""INSERT INTO fixture_provider
                (id,profile,correlation,merchant_id,entity_id,stage,amount_minor,currency,status)
                VALUES (?,?,?,?,?,?,?,?,'pending')""",
                (provider_id, action["profile"], action["id"], action["merchant_id"],
                 action["entity_id"], action["stage"], action["amount_minor"], action["currency"]))
        return provider_id

    def read(self, action):
        with transaction(self.path) as db:
            row = db.execute("SELECT * FROM fixture_provider WHERE profile=? AND correlation=?",
                             (action["profile"], action["id"])).fetchone()
        return dict(row) if row else None

    def settle(self, action):
        with transaction(self.path, write=True) as db:
            return db.execute("""UPDATE fixture_provider SET status='succeeded'
                WHERE profile=? AND correlation=? AND id=? AND status IN ('pending','succeeded')""",
                (action["profile"], action["id"], action["provider_id"])).rowcount == 1
