import json, re, subprocess, sys
repos = sys.argv[1:]
out = {}
for r in repos:
    d = {"repo": r}
    def gh(*args):
        p = subprocess.run(["gh", "api", *args], capture_output=True, text=True)
        return p.stdout
    meta = gh(f"repos/{r}")
    try:
        m = json.loads(meta)
        d["stars"] = m.get("stargazers_count"); d["pushed"] = (m.get("pushed_at") or "")[:10]
        d["license_api"] = (m.get("license") or {}).get("name"); d["archived"] = m.get("archived")
        d["desc"] = (m.get("description") or "")[:160]
    except Exception:
        pass
    rel = gh(f"repos/{r}/releases/latest")
    try:
        rj = json.loads(rel); d["release"] = rj.get("tag_name"); d["release_date"] = (rj.get("published_at") or "")[:10]
    except Exception:
        d["release"] = None
    lic = gh(f"repos/{r}/license")
    try:
        lj = json.loads(lic); d["license_text"] = subprocess.run(["bash","-c",f"echo {lj['content']!r} | tr -d \"'\" | base64 -d 2>/dev/null | head -c 700"],capture_output=True,text=True).stdout
    except Exception:
        d["license_text"] = ""
    rd = subprocess.run(["bash","-c",f"gh api repos/{r}/readme --jq .content 2>/dev/null | base64 -d 2>/dev/null | head -c 9000"],capture_output=True,text=True).stdout
    d["readme"] = rd
    d["images"] = re.findall(r'https://(?:raw\.githubusercontent\.com|user-images\.githubusercontent\.com|github\.com/user-attachments)[^\s"\')<>]+\.(?:png|jpg|gif|jpeg|webp)', rd)[:6]
    d["images_docs"] = re.findall(r'!\[[^\]]*\]\(([^)]+\.(?:png|jpg|gif|jpeg|webp))\)', rd)[:6]
    out[r] = d
json.dump(out, open("evidence2/raw.json","w"), ensure_ascii=False, indent=1)
for r,d in out.items():
    print(f"== {r} | {d.get('release')} {d.get('release_date')} | lic={d.get('license_api')} | stars={d.get('stars')} | pushed={d.get('pushed')}")
    print("   lic_text:", re.sub(r'\s+',' ',d.get('license_text',''))[:180])
    print("   imgs:", (d.get('images') or d.get('images_docs'))[:3])
