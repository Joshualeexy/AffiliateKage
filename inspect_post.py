import os
import requests
import json
import re
from dotenv import load_dotenv

load_dotenv()
headers = {"Authorization": f"Bearer {os.getenv('API_TOKEN', '')}"}
r = requests.get("https://api.ejiroinspire.com/api/admin/posts/1088", headers=headers, timeout=10)
post = r.json()
if "data" in post:
    post = post["data"]

print("=== POST 1088 METADATA ===")
print("Title:", post.get("title"))
print("Slug:", post.get("slug"))
print("Category:", post.get("category"))
print("Featured Image:", post.get("featured_image"))
print("Excerpt:", post.get("excerpt"))
content = post.get("content", "")
print("Content Length:", len(content))

h1s = re.findall(r"<h1[^>]*>(.*?)</h1>", content, re.I)
h2s = re.findall(r"<h2[^>]*>(.*?)</h2>", content, re.I)
h3s = re.findall(r"<h3[^>]*>(.*?)</h3>", content, re.I)
h4s = re.findall(r"<h4[^>]*>(.*?)</h4>", content, re.I)
imgs = re.findall(r"<img[^>]+src=[\"']([^\"']+)[\"']", content, re.I)
cards = re.findall(r"<div class=[\"']product-highlight-card[\"'][^>]*>", content, re.I)
tables = re.findall(r"<table[^>]*>", content, re.I)
aff_links = re.findall(r"href=[\"'](https?://[^\"]*amazon[^\"]*)[\"']", content, re.I)

print(f"H1 count: {len(h1s)}")
print(f"H2 count: {len(h2s)}")
for i, h in enumerate(h2s, 1):
    print(f"  H2 #{i}: {re.sub(r'<[^>]*>', '', h).strip()}")

print(f"H3 count: {len(h3s)}")
for i, h in enumerate(h3s, 1):
    print(f"  H3 #{i}: {re.sub(r'<[^>]*>', '', h).strip()}")

print(f"H4 count: {len(h4s)}")
print(f"Images in content: {len(imgs)}")
for img in imgs:
    print("  img:", img)
print(f"Product Highlight Cards: {len(cards)}")
print(f"Tables: {len(tables)}")
print(f"Affiliate links count: {len(aff_links)}")
for l in aff_links:
    print("  link:", l)
