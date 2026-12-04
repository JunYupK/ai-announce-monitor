from app.db import KST
from app.models import Post


def render_ask_prompt(post: Post, template: str) -> str:
    if post.summary:
        summary_lines = "\n".join(f"- {line}" for line in post.summary)
    else:
        summary_lines = "(요약 없음)"
    return template.format(
        company=post.company,
        date=post.published_at.astimezone(KST).strftime("%Y-%m-%d"),
        title_ko=post.title_ko or post.title,
        title=post.title,
        summary_lines=summary_lines,
        url=post.url or "(원문 링크 없음)",
    )
