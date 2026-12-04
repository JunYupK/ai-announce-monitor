import math
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.config import SourceConfig
from app.db import get_source_status, save_source_status
from app.models import SourceStatus

ALERT_AFTER_SEC = 1800
ZERO_ITEMS_ERROR = "파싱 결과 0건"


@dataclass(frozen=True)
class HealthAlert:
    kind: Literal["down", "recovered"]
    source: str
    message: str


def failures_to_alert(interval_sec: int) -> int:
    return math.ceil(ALERT_AFTER_SEC / interval_sec)


def record_result(conn, source: SourceConfig, *, ok: bool, item_count: int,
                  error: str | None, now: datetime) -> HealthAlert | None:
    st = get_source_status(conn, source.name) or SourceStatus(
        source.name, None, None, 0, None, 0, False)
    st.last_run_at = now
    st.last_item_count = item_count
    alert = None
    if ok and item_count > 0:
        st.last_success_at = now
        st.consecutive_failures = 0
        st.last_error = None
        if st.alerted:
            st.alerted = False
            alert = HealthAlert("recovered", source.name,
                                f"✅ {source.company}({source.name}) 수집이 복구됐어")
    else:
        st.consecutive_failures += 1
        st.last_error = ZERO_ITEMS_ERROR if ok else (error or "알 수 없음")
        if not st.alerted and st.consecutive_failures >= failures_to_alert(source.interval_sec):
            st.alerted = True
            alert = HealthAlert(
                "down", source.name,
                f"⚠️ {source.company}({source.name}) 수집이 {st.consecutive_failures}회 연속 실패 중이야."
                f" 마지막 오류: {st.last_error[:200]}")
    save_source_status(conn, st)
    return alert
