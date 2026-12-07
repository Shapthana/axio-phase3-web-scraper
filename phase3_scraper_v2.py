import asyncio, json, time, socket, ipaddress, hashlib, re, datetime
import psutil
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urldefrag
import httpx
from bs4 import BeautifulSoup
from protego import Protego

UA = "AxioResearchBot/1.0"
def validate(url):
    u=urlsplit(url)
    if u.scheme not in ("http","https") or not u.hostname or u.username or u.password or u.port not in (None,80,443):
        raise ValueError("Unsupported URL")
    for addr in socket.getaddrinfo(u.hostname,u.port or (443 if u.scheme=="https" else 80)):
        if not ipaddress.ip_address(addr[4][0]).is_global:
            raise ValueError("Non-public destination")
    return urldefrag(url)[0]

async def main():
    seeds=input("Public URLs (space separated): ").split()
    depth=max(0,min(5,int(input("Maximum depth [2]: ") or 2)))
    limit=max(1,min(100,int(input("Maximum pages [20]: ") or 20)))
    dynamic=input("Enable browser expansion? [y/N]: ").lower()=="y"
    external=input("Follow external links? [y/N]: ").lower()=="y"
    if not seeds: raise ValueError("Enter at least one URL")
    queue=[(0,u,0,None,"manual") for u in seeds]; seen=set(); hashes=set(); blocks=set()
    queued=set(seeds); peak=0
    process=psutil.Process()
    def memory():
        total=process.memory_info().rss
        for child in process.children(recursive=True):
            try: total+=child.memory_info().rss
            except psutil.Error: pass
        return total/1048576
    async def monitor():
        nonlocal peak
        while True:
            peak=max(peak,memory())
            await asyncio.sleep(.2)
    monitor_task=asyncio.create_task(monitor())
    pages=[]; errors=[]; redirects=[]; links=[]; robots={}; start=time.monotonic()
    hosts={urlsplit(u).hostname for u in seeds}
    async with httpx.AsyncClient(headers={"User-Agent":UA},timeout=25,follow_redirects=False,trust_env=False) as client:
        async def allowed(url):
            validate(url)
            u=urlsplit(url); origin=f"{u.scheme}://{u.netloc}"
            if origin not in robots:
                r=await client.get(origin+"/robots.txt")
                if r.status_code==404: robots[origin]=Protego.parse("")
                elif r.status_code==200: robots[origin]=Protego.parse(r.text)
                else: raise ValueError(f"robots.txt unavailable: {r.status_code}")
            if not robots[origin].can_fetch(url,UA): raise ValueError("robots.txt disallows")
        async def fetch(url):
            retries=0
            for _ in range(10):
                await allowed(url)
                await asyncio.sleep(1)
                async with client.stream("GET",url) as r:
                    if r.status_code in (301,302,303,307,308):
                        target=validate(urljoin(url,r.headers["location"]))
                        redirects.append({"from":url,"to":target,"status":r.status_code})
                        if not external and urlsplit(target).hostname not in hosts: raise ValueError("External redirect disabled")
                        url=target; continue
                    if r.status_code==429 and retries<1:
                        delay=r.headers.get("Retry-After","5")
                        if not delay.isdigit() or int(delay)>30: raise ValueError("Retry-After exceeds supported retry policy")
                        retries+=1
                        await asyncio.sleep(max(1,int(delay)))
                        continue
                    if r.status_code!=200: raise ValueError(f"HTTP {r.status_code}; Retry-After={r.headers.get('Retry-After')}")
                    data=bytearray()
                    async for b in r.aiter_bytes():
                        data.extend(b)
                        if len(data)>20_000_000: raise ValueError("Response exceeds size limit")
                    return url,bytes(data),r.headers.get("content-type","")
            raise ValueError("Redirect limit")
        async def render(url):
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                browser=await pw.chromium.launch()
                try:
                    page=await browser.new_page(user_agent=UA,service_workers="block",accept_downloads=False)
                    async def guard(route):
                        try:
                            target=route.request.url
                            if route.request.method!="GET": raise ValueError("Non-GET blocked")
                            if not external and urlsplit(target).hostname not in hosts: raise ValueError("External blocked")
                            await allowed(target)
                            await route.continue_()
                        except Exception: await route.abort()
                    await page.route("**/*",guard)
                    response=await page.goto(url,wait_until="domcontentloaded",timeout=30000)
                    if not response or response.status>=400: raise ValueError("Browser navigation failed")
                    actions=[]
                    for _ in range(5):
                        buttons=page.get_by_role("button",name=re.compile(r"^(read more|show more|load more|expand|view more)$",re.I))
                        if not await buttons.count(): break
                        try:
                            button=buttons.first
                            if not await button.is_visible(): break
                            before=await page.content()
                            await button.click(timeout=3000)
                            await page.wait_for_timeout(1000)
                            if await page.content()==before: break
                            actions.append("expanded button")
                        except Exception: break
                    for _ in range(3):
                        before=await page.locator("body").inner_text()
                        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                        await page.wait_for_timeout(800)
                        if await page.locator("body").inner_text()==before: break
                        actions.append("scroll revealed content")
                    return page.url,await page.content(),actions
                finally: await browser.close()
        while queue and len(seen)<limit:
            queue.sort(key=lambda x:(x[0],x[2]))
            _,url,d,parent,discovery=queue.pop(0)
            if url in seen: continue
            seen.add(url); t=time.monotonic()
            try:
                final,data,ctype=await fetch(url)
                record={"input_url":url,"final_url":final,"depth":d,"http_status":200,"method":"httpx","actions":[],"parent_url":parent,"discovery_method":discovery,"warnings":[]}
                if "pdf" in ctype or data.startswith(b"%PDF"):
                    import fitz
                    with fitz.open(stream=data,filetype="pdf") as doc:
                        record["full_text"]="\n".join(pg.get_text() for pg in doc)
                elif "html" in ctype:
                    soup=BeautifulSoup(data,"html.parser")
                    visible=soup.get_text(" ",strip=True)
                    controls=soup.find_all(["button","summary","a"],string=re.compile(r"read more|show more|load more|expand|view more",re.I))
                    needs_browser=bool(controls or (soup.find("script") and len(visible)<1000) or soup.select_one("[data-infinite-scroll], [aria-expanded=false]"))
                    if dynamic and needs_browser:
                        try:
                            new,html,actions=await render(final)
                            if new!=final: redirects.append({"from":final,"to":new,"status":"browser"})
                            final=new; soup=BeautifulSoup(html,"html.parser")
                            record.update(final_url=final,method="playwright",actions=actions)
                        except Exception as e:
                            record["warnings"].append("Browser fallback failed: "+str(e))
                            errors.append({"url":final,"stage":"browser","error":str(e)})
                    record["title"]=soup.title.get_text(" ",strip=True) if soup.title else ""
                    record["headings"]=[x.get_text(" ",strip=True) for x in soup.select("h1,h2,h3,h4,h5,h6")]
                    record["tables"]=[[[c.get_text(" ",strip=True) for c in row.select("th,td")] for row in table.select("tr")] for table in soup.select("table")]
                    record["images"]=[{"url":urljoin(final,x.get("src","")),"alt":x.get("alt","")} for x in soup.select("img[src]")]
                    found=[]
                    for a in soup.select("a[href]"):
                        target=urldefrag(urljoin(final,a["href"]))[0]
                        if urlsplit(target).scheme not in ("http","https"): continue
                        label=a.get_text(" ",strip=True)
                        priority=bool(re.search(r"read more|show more|load more|next|continue reading",label,re.I) or "next" in a.get("rel",[]))
                        item={"from":final,"url":target,"label":label,"priority":priority}
                        found.append(item); links.append(item)
                    record["links"]=found
                    for item in sorted(found,key=lambda x:not x["priority"]):
                        target=item["url"]
                        if re.search(r"/(?:login|logout|register|signup|cart|checkout|privacy|terms)(?:/|$)",urlsplit(target).path,re.I): continue
                        if d<depth and (external or urlsplit(target).hostname in hosts) and target not in queued and len(queue)<limit*10:
                            queued.add(target)
                            queue.append((0 if item["priority"] else 2,target,d+1,final,"priority_link" if item["priority"] else "link"))
                    for x in soup.select("script,style,nav,footer,header,aside,noscript"): x.decompose()
                    main=soup.select_one("main,article") or soup
                    record["paragraphs"]=[x.get_text(" ",strip=True) for x in main.select("p")]
                    record["full_text"]=main.get_text("\n",strip=True)
                    record["metadata"]={m.get("name") or m.get("property"):m.get("content") for m in soup.select("meta[content]") if m.get("name") or m.get("property")}
                    record["content_blocks"]=[]
                    for node in main.select("p,blockquote,li,h1,h2,h3,h4,h5,h6,div"):
                        if node.find(["p","blockquote","li","div","h1","h2","h3","h4","h5","h6"]): continue
                        text=node.get_text(" ",strip=True)
                        if not text: continue
                        key=hashlib.sha256(" ".join(text.split()).casefold().encode()).hexdigest()
                        record["content_blocks"].append({"text":text,"tag":node.name,"hash":key,"duplicate":key in blocks})
                        blocks.add(key)
                else: raise ValueError("Unsupported content type: "+ctype)
                record["word_count"]=len(record["full_text"].split())
                record["character_count"]=len(record["full_text"])
                if record["word_count"]<20: record["warnings"].append("Low text yield; completeness unverified")
                digest=hashlib.sha256(record["full_text"].encode()).hexdigest()
                record.update(content_hash=digest,duplicate=digest in hashes,seconds=round(time.monotonic()-t,3))
                hashes.add(digest); pages.append(record)
                print("OK",final)
            except Exception as e:
                errors.append({"url":url,"stage":"fetch","error":str(e)})
                print("FAILED",url,str(e))
    monitor_task.cancel()
    await asyncio.gather(monitor_task,return_exceptions=True)
    out=Path("output")/datetime.datetime.now().strftime("%Y%m%d_%H%M%S"); out.mkdir(parents=True,exist_ok=True)
    result={"input_urls":seeds,"statistics":{"attempted":len(seen),"scraped":len(pages),"errors":len(errors),"redirects":len(redirects),"seconds":round(time.monotonic()-start,3),"peak_process_tree_mib":round(peak,2),"pending_urls":len(queue),"httpx_pages":sum(p["method"]=="httpx" for p in pages),"playwright_pages":sum(p["method"]=="playwright" for p in pages)},"pages":pages,"redirect_history":redirects,"errors":errors}
    for name,obj in [("scraping_details",result),("discovered_links",links),("redirect_history",redirects),("scraping_errors",errors)]:
        (out/(name+".json")).write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding="utf-8")
    (out/"extracted_content.txt").write_text("\n\n".join(x["final_url"]+"\n"+x["full_text"] for x in pages if not x["duplicate"]),encoding="utf-8")
    print("Saved:",out.resolve())
if __name__=="__main__": asyncio.run(main())