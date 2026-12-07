import os
import requests
import json
import re
from dotenv import load_dotenv

load_dotenv()
headers = {"Authorization": f"Bearer {os.getenv('API_TOKEN', '')}"}

for post_id in [1088, 1087, 1086, 1085, 1084, 1083]:
    r = requests.get(f"https://api.ejiroinspire.com/api/admin/posts/{post_id}", headers=headers, timeout=10)
    post = r.json().get("data", {})
    content = post.get("content", "")
    
    title = post.get("title")
    imgs = len(re.findall(r"<img[^>]+src=", content, re.I))
    cards = len(re.findall(r"product-highlight-card", content, re.I))
    tables = len(re.findall(r"<table", content, re.I))
    aff = re.findall(r"href=[\"'](https?://[^\"]*amazon[^\"]*)[\"']", content, re.I)
    direct_dp = [l for l in aff if "/dp/" in l]
    search_s = [l for l in aff if "/s?" in l]
    h2s = len(re.findall(r"<h2", content, re.I))
    h3s = len(re.findall(r"<h3", content, re.I))
    
    print(f"[{post_id}] {title}")
    print(f"      Category: {post.get('category', {}).get('name') if isinstance(post.get('category'), dict) else post.get('category')}")
    print(f"      Content Length: {len(content)} chars | H2s: {h2s} | H3s: {h3s}")
    print(f"      Images in body: {imgs} | Product Cards: {cards} | Tables: {tables}")
    print(f"      Amazon Links: {len(aff)} (Direct /dp/: {len(direct_dp)}, Search /s?: {len(search_s)})")
    if aff:
        print(f"      Sample link: {aff[0]}")
    print("-" * 70)
