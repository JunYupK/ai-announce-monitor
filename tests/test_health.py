from app.db import get_source_status
from app.health import failures_to_alert, record_result
from tests.conftest import NOW


def test_failures_to_alert():
    assert failures_to_alert(300) == 6
    assert failures_to_alert(900) == 2


def test_alerts_once_after_six_failures_for_300s_source(conn, src_openai):
    alerts = [record_result(conn, src_openai, ok=False, item_count=0, error="403", now=NOW) for _ in range(8)]
    assert [a.kind for a in alerts if a] == ["down"] and alerts[5] is not None
    msg = alerts[5].message
    assert msg == "⚠️ OpenAI(openai) 수집이 6회 연속 실패 중이야. 마지막 오류: 403"
    assert alerts[5].source == "openai"


def test_zero_items_counts_as_failure(conn, src_anthropic):
    for _ in range(5):
        assert record_result(conn, src_anthropic, ok=True, item_count=0, error=None, now=NOW) is None
    assert record_result(conn, src_anthropic, ok=True, item_count=0, error=None, now=NOW).kind == "down"
    st = get_source_status(conn, "anthropic")
    assert st.last_error == "파싱 결과 0건" and st.consecutive_failures == 6 and st.alerted


def test_recovery_alert_once(conn, src_xai):
    record_result(conn, src_xai, ok=False, item_count=0, error="x", now=NOW)
    assert record_result(conn, src_xai, ok=False, item_count=0, error="x", now=NOW).kind == "down"
    rec = record_result(conn, src_xai, ok=True, item_count=7, error=None, now=NOW)
    assert rec.kind == "recovered" and rec.message == "✅ xAI(xai) 수집이 복구됐어"
    assert record_result(conn, src_xai, ok=True, item_count=7, error=None, now=NOW) is None
    st = get_source_status(conn, "xai")
    assert (st.consecutive_failures, st.last_error, st.last_item_count, st.alerted) == (0, None, 7, False)
    assert st.last_success_at == NOW and st.last_run_at == NOW


def test_failures_below_threshold_then_success_no_alert(conn, src_openai):
    for _ in range(5):
        assert record_result(conn, src_openai, ok=False, item_count=0, error="e", now=NOW) is None
    assert record_result(conn, src_openai, ok=True, item_count=3, error=None, now=NOW) is None
    assert get_source_status(conn, "openai").consecutive_failures == 0


def test_down_message_truncates_error_and_handles_none(conn, src_xai):
    record_result(conn, src_xai, ok=False, item_count=0, error=None, now=NOW)
    a = record_result(conn, src_xai, ok=False, item_count=0, error=None, now=NOW)
    assert a.message.endswith("마지막 오류: 알 수 없음")


def test_down_message_error_cut_to_200(conn, src_xai):
    record_result(conn, src_xai, ok=False, item_count=0, error="y" * 500, now=NOW)
    a = record_result(conn, src_xai, ok=False, item_count=0, error="y" * 500, now=NOW)
    assert a.message.endswith("마지막 오류: " + "y" * 200)
