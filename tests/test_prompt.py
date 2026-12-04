from datetime import datetime, timezone

from app.prompt import render_ask_prompt


def test_render_ask_prompt_matches_spec_example(post_pqc, cfg):
    out = render_ask_prompt(post_pqc, cfg.ask_prompt)
    assert out.startswith("Anthropic이 2026-12-02에 공식 발표를 냈어.")
    assert "- 빅테크 8곳 공동 서명\n- NIST PQC 알고리즘 채택 지지\n- 구체적 시한은 없음" in out
    assert "원문: https://www.anthropic.com/news/joint-statement-post-quantum-cryptography" in out


def test_render_ask_prompt_without_summary(post_no_summary, cfg):
    out = render_ask_prompt(post_no_summary, cfg.ask_prompt)
    assert "(요약 없음)" in out
    assert f"제목: {post_no_summary.title}\n" in out  # title_ko 없으면 원제


def test_date_is_kst(post_factory, cfg):
    p = post_factory(published_at=datetime(2026, 12, 1, 20, 0, tzinfo=timezone.utc))  # KST 12/2 05:00
    assert render_ask_prompt(p, cfg.ask_prompt).startswith("Anthropic이 2026-12-02에")


def test_braces_in_title_do_not_break_template(post_factory, cfg):
    p = post_factory(title="{x} {0}", title_ko=None)
    assert "{x} {0}" in render_ask_prompt(p, cfg.ask_prompt)
