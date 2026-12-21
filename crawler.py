# -*- coding: utf-8 -*-
"""게시판 크롤러.

전략: 정교한 게시판별 파서 대신 '범용 링크 추출 + 새 글 감지'를 사용.
- 페이지의 모든 링크 중 게시글일 가능성이 있는 것(제목 길이, 도메인 조건)을 수집
- 첫 실행 때 전부 baseline으로 저장(알림 없음)
- 이후 실행에서 '처음 보는 링크'만 새 글로 처리
→ 메뉴/네비게이션 링크가 섞여도 항상 존재하므로 새 글로 잡히지 않음.
  게시판 HTML 구조가 조금 바뀌어도 계속 동작하는 견고한 방식.
"""
import re
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "Mozilla/5.0 (personal notice monitor; contact via repo)"}

# 게시글이 아닐 가능성이 높은 링크 제외 패턴
SKIP_HREF = re.compile(
    r"(login|logout|sitemap|#|javascript:|mailto:|\.pdf$|\.hwp$|\.jpg$|\.png$"
    r"|/category/|/tag/|/page/|paged=|/wp-|facebook|instagram|twitter|youtube)",
    re.I,
)
MIN_TITLE_LEN = 10  # 이보다 짧은 링크 텍스트는 메뉴일 가능성이 높음
# 생활관/LnL(워드프레스 게시판)은 글 링크가 href가 아니라 onclick="go_board_view('6832')" 형태.
# 실제 글 주소는 https://<host>/6832/
BOARD_VIEW = re.compile(r"go_board_view\(\s*'(\d+)'\s*\)")


def fetch_board(source):
    """소스 하나에서 (title, url) 후보 목록을 반환."""
    resp = requests.get(source["url"], headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    base_host = urlparse(source["url"]).netloc
    posts, seen_here = [], set()
    for a in soup.find_all("a", href=True):
        title = " ".join(a.get_text(" ", strip=True).split())
        m = BOARD_VIEW.search(a.get("onclick", ""))
        if m:
            href = f"https://{base_host}/{m.group(1)}/"
            if len(title) >= MIN_TITLE_LEN and href not in seen_here:
                seen_here.add(href)
                posts.append({"source": source["name"], "source_id": source["id"], "title": title, "url": href})
            continue
        href = urljoin(source["url"], a["href"])
        if (
            urlparse(href).netloc != base_host
            or SKIP_HREF.search(href)
            or len(title) < MIN_TITLE_LEN
            or href == source["url"]
        ):
            continue
        if href in seen_here:
            continue
        seen_here.add(href)
        posts.append({"source": source["name"], "source_id": source["id"], "title": title, "url": href})
    return posts


def crawl_all(sources, seen_urls, baselined=None):
    """모든 소스를 돌며 새 글만 반환. seen_urls·baselined는 in-place 갱신됨.

    baselined: 기준선 저장을 마친 소스 id 집합. 새로 추가(또는 파서가 고쳐진) 소스는
    첫 수집 때 기존 글을 알림 없이 기준선으로만 저장해서 옛 글 폭탄을 막는다.
    None이면 이 동작 없이 전부 새 글로 처리(전체 첫 실행용).
    """
    new_posts, errors = [], []
    for src in sources:
        try:
            posts = fetch_board(src)
        except Exception as e:  # 한 게시판이 죽어도 나머지는 계속
            errors.append(f"{src['name']}: {e}")
            continue
        silent = baselined is not None and src["id"] not in baselined
        for post in posts:
            if post["url"] not in seen_urls:
                seen_urls.add(post["url"])
                if not silent:
                    new_posts.append(post)
        if baselined is not None and posts:
            baselined.add(src["id"])
    return new_posts, errors
