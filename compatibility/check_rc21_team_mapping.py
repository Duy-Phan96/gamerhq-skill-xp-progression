"""Offline Phase 5 + actual RC21 recruitment mapping compatibility."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import json

from database import db
from services import team_recruitment_roles as team
from services import ticket_service
from services.progression_role_policy import require_unreserved_role


class ActualTeamMappingTests(TestCase):
    def test_all_reviewed_positions_and_guild_isolation(self):
        with TemporaryDirectory() as tmp, patch.object(db, "DB_PATH", Path(tmp) / "state.db"):
            db.init_db()
            guild = SimpleNamespace(id=1)
            other = SimpleNamespace(id=2)
            self.assertIn(team.COMMENTATOR, ticket_service.TEAM_APPLICATIONS)
            for index, kind in enumerate(ticket_service.TEAM_APPLICATIONS):
                role = SimpleNamespace(id=1570000000000001000 + index)
                db.set_setting(team.key(guild, kind), json.dumps({"role_id":role.id, "permissions":0}))
                self.assertEqual(team.mapping(guild, kind)["role_id"], role.id)
                with self.assertRaisesRegex(ValueError, "team roles"):
                    require_unreserved_role(guild, role)
                self.assertIs(require_unreserved_role(other, role), role)
            ordinary = SimpleNamespace(id=1570000000000002000)
            self.assertIs(require_unreserved_role(guild, ordinary), ordinary)
            db.set_setting(team.key(guild, team.COMMENTATOR), '{"role_id":"malformed"}')
            with self.assertRaisesRegex(ValueError, "could not be verified"):
                require_unreserved_role(guild, ordinary)
