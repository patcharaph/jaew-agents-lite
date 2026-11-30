from jaew_lite.approvals import list_approvals
from jaew_lite.demo import seed


def test_demo_seed_tells_the_whole_story(settings, conn):
    result = seed(settings)
    states = dict(conn.execute("SELECT shop_id, state FROM jobs").fetchall())
    assert states == {"demo-shop": "DELIVERED", "noodle-corner": "FAILED"}
    assert {a.kind for a in list_approvals(conn)} == {"status_report", "social_post", "github_issue"}
    assert all(a.status == "PENDING" for a in list_approvals(conn))
    assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    assert result["drafted"] == 3
