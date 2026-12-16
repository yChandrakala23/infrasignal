"""Browser end-to-end check. Start the server first, then (from backend/):
    OFFICER_EMAIL=... OFFICER_PASSWORD=... AUTHORITY_EMAIL=... AUTHORITY_PASSWORD=... python scripts/e2e_browser_check.py
Needs: pip install playwright && playwright install chromium. Writes screenshots and browse_results.json next to the OUT path below."""
import json, os, sys
from playwright.sync_api import sync_playwright
BASE=os.getenv("BASE_URL","http://localhost:8000"); OUT=os.getenv("E2E_OUT","e2e_output/")
os.makedirs(OUT, exist_ok=True)
results=[]; 
def rec(name, ok, detail=""):
    results.append({"test":name,"ok":bool(ok),"detail":detail}); print(("PASS" if ok else "FAIL"), name, detail)
def is_noise(t):  # blocked external hosts (map tiles, fonts, nominatim) in the sandbox
    return any(x in t for x in ("tile.openstreetmap","ERR_","Failed to load resource","403","net::","fonts.g","unpkg","cartocdn","nominatim"))
with sync_playwright() as p:
    b=p.chromium.launch(); 
    def page(name):
        ctx=b.new_context(viewport={"width":1366,"height":850}); pg=ctx.new_page(); errs=[]
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: errs.append(m.text) if m.type=="error" and not is_noise(m.text) else None)
        return pg, errs
    # citizen
    pg,errs=page("citizen"); pg.goto(BASE+"/citizen"); pg.wait_for_timeout(2500)
    rec("citizen loads", "InfraSignal" in pg.title() or pg.locator("header,nav").count()>0, pg.title())
    rec("citizen map initialised", pg.locator(".leaflet-container").count()>0)
    pg.screenshot(path=OUT+"citizen_map.png")
    for t in ("plan","report","track","about","map"):
        pg.click(f'[data-t="{t}"]'); pg.wait_for_timeout(700)
        vis=pg.locator(f"section#{t}").is_visible() if pg.locator(f"section#{t}").count() else None
        rec(f"citizen tab {t} opens", vis is not False, f"visible={vis}")
        if t in("plan","report"): pg.screenshot(path=OUT+f"citizen_{t}.png")
    rec("citizen no JS errors", not errs, "; ".join(errs[:3]))
    # Explore tab (added from the product-ui branch, in the existing look)
    pg,errs=page("explore"); pg.goto(BASE+"/citizen#explore"); pg.wait_for_timeout(3500)
    rec("explore opens from #explore link", pg.locator("section#explore").is_visible())
    rec("explore map initialised", pg.locator("#xp-map.leaflet-container").count()>0)
    try: pg.wait_for_selector("#explore .stat", timeout=15000)
    except Exception: pass
    rec("explore KPI tiles filled", pg.locator("#explore .stat").count()>=3 and "Loading" not in pg.locator("#explore .stat").first.inner_text(), pg.locator("#explore .stat").first.inner_text().replace("\n"," ")[:60])
    pg.wait_for_timeout(1500)
    rec("explore lists problem spots", pg.locator("#xp-spots li").count()>0)
    n_before=pg.locator("#explore .leaflet-overlay-pane path, #explore .leaflet-marker-pane *").count()
    tog=pg.locator("#explore [data-xl]")
    if tog.count():
        paths=lambda: pg.evaluate("document.querySelectorAll('#xp-map .leaflet-overlay-pane path').length")
        marks=lambda: pg.evaluate("document.querySelectorAll('#xp-map .leaflet-marker-pane > *').length")
        m0=marks(); pg.locator('#explore [data-xl="reports"]').uncheck(); pg.wait_for_timeout(800); m1=marks()
        pg.locator('#explore [data-xl="reports"]').check(); pg.wait_for_timeout(800)
        rec("explore 'Problems' toggle hides and restores the pins", m1<m0 and marks()==m0, f"pins {m0} -> {m1} -> {marks()}")
        p0=paths(); pg.locator('#explore [data-xl="wards"]').check(); pg.wait_for_timeout(4000)
        rec("explore 'Ward boundaries' toggle draws the ward map", paths()>p0+50, f"shapes {p0} -> {paths()}")
        pg.locator('#explore [data-xl="wards"]').uncheck()
    pg.fill("#xp-q","hosur"); pg.wait_for_timeout(1500)
    rec("explore road search returns roads", pg.locator("#xp-res *").count()>0)
    pg.screenshot(path=OUT+"citizen_explore.png")
    rec("explore no JS errors", not errs, "; ".join(errs[:3]))
    # dashcam upload tab (citizen) - real upload through the browser
    pg,errs=page("dashcam"); pg.goto(BASE+"/citizen"); pg.wait_for_timeout(1500)
    pg.click('[data-t="dashcam"]'); pg.wait_for_timeout(1200)
    body=pg.locator("section#dashcam").inner_text().lower()
    rec("dashcam tab shows the AI-suggested / unverified disclosure", "unverified" in body or "not verified" in body, body[:80].replace("\n"," "))
    vid=os.getenv("E2E_VIDEO"); gpx=os.getenv("E2E_GPX")
    if vid and gpx and os.path.exists(vid):
        pg.set_input_files("#dc-video", vid); pg.set_input_files("#dc-track", gpx)
        pg.click("#dc-submit"); pg.wait_for_timeout(6000)
        msg=pg.locator("#dc-done").inner_text().lower()
        rec("dashcam upload accepted from the browser", "unverified" in msg and ("processed" in msg or "queued" in msg or "received" in msg), msg[:160].replace("\n"," "))
        pg.screenshot(path=OUT+"citizen_dashcam.png")
    rec("dashcam tab no JS errors", not errs, "; ".join(errs[:3]))
    # about tab credits
    pg,errs=page("about"); pg.goto(BASE+"/citizen#about"); pg.wait_for_timeout(1200)
    rec("about tab credits OpenStreetMap, KGIS and ODbL", all(x in pg.locator("section#about").inner_text() for x in ("OpenStreetMap","KGIS","ODbL")))
    # smart route planner
    pg,errs=page("route"); pg.goto(BASE+"/route"); pg.wait_for_timeout(2500)
    rec("route planner loads + map", pg.locator(".leaflet-container").count()>0); pg.screenshot(path=OUT+"route.png")
    rec("route planner no JS errors", not errs, "; ".join(errs[:3]))
    # gov login
    for role,url,email,pw in (("officer","/gov",os.environ["OFFICER_EMAIL"],os.environ["OFFICER_PASSWORD"]),("authority","/authority",os.environ["AUTHORITY_EMAIL"],os.environ["AUTHORITY_PASSWORD"])):
        pg,errs=page(role); pg.goto(BASE+url); pg.wait_for_timeout(1200)
        pg.fill("#em",email); pg.fill("#pw",pw); pg.click("form button[type=submit], form button, .login button"); pg.wait_for_timeout(3500)
        if role=="officer":
            views=pg.locator(".side button").all_inner_texts(); rec("gov signs in, sidebar", len(views)>=10, str([v.split(chr(10))[0] for v in views]))
            pg.screenshot(path=OUT+"gov_overview.png")
            for v in ("dashcam","works","documents","kppp","matching","collection","imports","roads","contractors","evaluation"):
                pg.click(f'.side button[data-v="{v}"]'); pg.wait_for_timeout(30000 if v=="evaluation" else 1800)
                body=pg.locator("#view").inner_text()
                bad=("Loading…" in body and len(body)<20) or pg.locator("#view .notice.bad").count()>0
                rec(f"gov view {v}", not bad, body[:90].replace("\n"," | "))
                if v in("dashcam","kppp","works"): pg.screenshot(path=OUT+f"gov_{v}.png")
        else:
            rec("authority signs in", pg.locator(".leaflet-container, table, .card").count()>0); pg.screenshot(path=OUT+"authority.png")
        rec(f"{role} no JS errors", not errs, "; ".join(errs[:3]))
    b.close()
json.dump(results,open(OUT+"browse_results.json","w"),indent=1)
print(sum(r["ok"] for r in results),"/",len(results))
