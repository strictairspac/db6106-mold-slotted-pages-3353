from redis.exceptions import RedisError
from src.config.resources import cache, engine
from src.services import cases, runs, reviews, versions


def new_case(data, user):
    with engine.begin() as db:
        return cases.create(db, data, user["username"])


def new_run(case_id, data, user):
    with engine.begin() as db:
        run = runs.enqueue(
            db, case_id, data.parameter, user["username"],
            version_id=data.version_id, trial=data.trial,
        )
    try:
        cache.lpush("workbench:wake", str(run["id"]))
        cache.ltrim("workbench:wake", 0, 99)
    except RedisError:
        # The database holds the durable queue. The worker also polls it.
        pass
    return run


def new_review(run_id, data, user):
    with engine.begin() as db:
        return reviews.sign(db, run_id, data, user["username"])


def new_version(case_id, data, user):
    with engine.begin() as db:
        return versions.submit_revision(db, case_id, data.payload, data.note, user["username"])


def list_versions(case_id):
    with engine.connect() as db:
        cases.get(db, case_id)
        return versions.list_for_case(db, case_id)
