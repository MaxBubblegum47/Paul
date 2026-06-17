import os
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore


def make_scheduler(db_path: str) -> BackgroundScheduler:
    abs_path = os.path.abspath(db_path)
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    jobstores = {
        'default': SQLAlchemyJobStore(url=f'sqlite:///{abs_path}')
    }
    return BackgroundScheduler(jobstores=jobstores)
