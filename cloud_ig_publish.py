#!/usr/bin/env python3
"""Read the public IG schedule and publish when the time is due.

Used by Cursor automation. Needs:
  IG_USER_ID, IG_ACCESS_TOKEN, GH_TOKEN or GITHUB_TOKEN
"""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCHEDULE = ROOT / "schedule.json"
OWNER = "yau0224"
REPO = "ptcg-ig-schedule"
API_VERSION = "v27.0"
HK = timezone(timedelta(hours=8))
UA = "Mozilla/5.0"


def ssl_ctx() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def github_token() -> str:
    return (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()


def github_request(method: str, path: str, payload: dict | None = None) -> dict:
    token = github_token()
    if not token:
        raise RuntimeError("未設定 GH_TOKEN，未能更新雲端排程")
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": UA,
            "Content-Type": "application/json",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30, context=ssl_ctx()) as res:
            body = res.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:240]
        raise RuntimeError(f"GitHub 回應 {exc.code}：{detail}") from exc


def load_schedule() -> dict:
    if SCHEDULE.exists():
        data = json.loads(SCHEDULE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    req = urllib.request.Request(
        f"https://raw.githubusercontent.com/{OWNER}/{REPO}/main/schedule.json",
        headers={"User-Agent": UA, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20, context=ssl_ctx()) as res:
        data = json.loads(res.read().decode("utf-8"))
    return data if isinstance(data, dict) else {}


def save_schedule(data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    SCHEDULE.write_text(text, encoding="utf-8")
    sha = ""
    try:
        current = github_request("GET", f"/repos/{OWNER}/{REPO}/contents/schedule.json")
        sha = str(current.get("sha") or "")
    except RuntimeError:
        sha = ""
    payload = {
        "message": "Update IG schedule status",
        "content": __import__("base64").b64encode(text.encode("utf-8")).decode("ascii"),
        "branch": "main",
    }
    if sha:
        payload["sha"] = sha
    github_request("PUT", f"/repos/{OWNER}/{REPO}/contents/schedule.json", payload)


def ig_request(host: str, path: str, token: str, fields: dict | None = None) -> dict:
    url = f"https://{host}/{API_VERSION}/{path}"
    data = None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if fields is not None:
        data = urllib.parse.urlencode(fields).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if fields is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=40, context=ssl_ctx()) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            message = json.loads(body).get("error", {}).get("message") or body[:180]
        except json.JSONDecodeError:
            message = body[:180]
        raise RuntimeError(f"Instagram 回應 {exc.code}：{message}") from exc


def wait_container(host: str, container_id: str, token: str) -> None:
    for _ in range(30):
        data = ig_request(host, f"{container_id}?fields=status_code", token)
        status = data.get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram 處理圖片失敗：{status}")
        time.sleep(2)
    raise RuntimeError("Instagram 處理圖片逾時")


def public_image_ready(url: str) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/jpeg"})
    with urllib.request.urlopen(req, timeout=20, context=ssl_ctx()) as res:
        head = res.read(3)
    if head[:2] != b"\xff\xd8":
        raise RuntimeError("公開網址返回的不是 JPEG")


def publish(urls: list[str], caption: str) -> dict:
    ig_user_id = (os.environ.get("IG_USER_ID") or "").strip()
    token = (os.environ.get("IG_ACCESS_TOKEN") or "").strip()
    host = (os.environ.get("IG_API_HOST") or "graph.facebook.com").strip()
    if not ig_user_id or not token:
        raise RuntimeError("未設定 IG_USER_ID 或 IG_ACCESS_TOKEN，未能出 post。")
    if not urls or len(urls) > 10:
        raise RuntimeError("Instagram 一次最多 10 張圖")
    for url in urls:
        public_image_ready(url)
    if len(urls) == 1:
        created = ig_request(host, f"{ig_user_id}/media", token, {"image_url": urls[0], "caption": caption})
        container_id = str(created.get("id") or "")
        if not container_id:
            raise RuntimeError("Instagram 沒有返回圖片容器")
        wait_container(host, container_id, token)
    else:
        children = []
        for url in urls:
            created = ig_request(host, f"{ig_user_id}/media", token, {"image_url": url, "is_carousel_item": "true"})
            child_id = str(created.get("id") or "")
            if not child_id:
                raise RuntimeError("Instagram 沒有返回圖片容器")
            wait_container(host, child_id, token)
            children.append(child_id)
        created = ig_request(
            host,
            f"{ig_user_id}/media",
            token,
            {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption},
        )
        container_id = str(created.get("id") or "")
        if not container_id:
            raise RuntimeError("Instagram 沒有返回輪播容器")
        wait_container(host, container_id, token)
    published = ig_request(host, f"{ig_user_id}/media_publish", token, {"creation_id": container_id})
    media_id = str(published.get("id") or "")
    if not media_id:
        raise RuntimeError("Instagram 沒有確認出 post")
    permalink = ""
    try:
        info = ig_request(host, f"{media_id}?fields=permalink", token)
        permalink = str(info.get("permalink") or "")
    except RuntimeError:
        permalink = ""
    return {"id": media_id, "permalink": permalink}


def parse_when(raw: str) -> datetime:
    when = datetime.fromisoformat(raw)
    if when.tzinfo is None:
        when = when.replace(tzinfo=HK)
    return when.astimezone(HK)


def main() -> None:
    data = load_schedule()
    status = data.get("status") or "none"
    if status != "scheduled":
        print(f"skip status={status}")
        return
    when = parse_when(str(data.get("when") or ""))
    now = datetime.now(HK)
    if now < when:
        print(f"wait until {when.isoformat(timespec='minutes')}")
        return
    data["status"] = "posting"
    data["error"] = ""
    save_schedule(data)
    try:
        result = publish(list(data.get("imageUrls") or []), str(data.get("caption") or ""))
    except Exception as exc:
        data["status"] = "failed"
        data["error"] = str(exc) or "出 post 失敗"
        save_schedule(data)
        raise
    data["status"] = "posted"
    data["error"] = ""
    data["postId"] = result.get("id") or ""
    data["permalink"] = result.get("permalink") or ""
    save_schedule(data)
    print("posted", data["postId"], data["permalink"])


if __name__ == "__main__":
    main()
