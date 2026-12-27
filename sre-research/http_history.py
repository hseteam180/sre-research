"""HTTP metadata only. Never persist raw URLs, headers or bodies."""

import logging
from collections import Counter
from statistics import fmean, quantiles

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database import Database, HttpCall
from schemas import HistoryDeleted, HttpStats, Latency


def record(database: Database, method: str, route: str, status: int, elapsed: float) -> None:
    try:
        with database.session(False) as db:
            db.add(HttpCall(method=method, route=route, status=status, elapsed_ms=elapsed))
    except SQLAlchemyError:
        logging.getLogger(__name__).warning("HTTP telemetry unavailable")


def summary(db: Session) -> HttpStats:
    statuses: Counter[int] = Counter()
    routes: Counter[str] = Counter()
    times: list[float] = []
    columns = select(HttpCall.method, HttpCall.route, HttpCall.status, HttpCall.elapsed_ms)
    for method, route, status, elapsed in db.execute(columns.execution_options(yield_per=1000)):
        statuses[status] += 1
        routes[f"{method} {route}"] += 1
        times.append(elapsed)
    latency = None
    if times:
        cuts = quantiles(times, n=100, method="inclusive") if len(times) > 1 else times * 99
        latency = Latency(mean=fmean(times), p50=cuts[49], p90=cuts[89], p95=cuts[94], p99=cuts[98])
    failed = sum(count for status, count in statuses.items() if status >= 400)
    return HttpStats(
        total_requests=len(times),
        successful_requests=len(times) - failed,
        failed_requests=failed,
        requests_by_status=statuses,
        requests_by_route=routes,
        response_time_ms=latency,
    )


def clear(db: Session) -> HistoryDeleted:
    return HistoryDeleted(deleted=db.query(HttpCall).delete(synchronize_session=False))
