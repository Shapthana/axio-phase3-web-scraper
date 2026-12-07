import asyncio, json, time, socket, ipaddress, hashlib, re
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
    queue=[(u,0) for u in seeds]; seen=set(); hashes=set()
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
            for _ in range(10):
                await allowed(url)
                await asyncio.sleep(1)
                async with client.stream("GET",url) as r:
                    if r.status_code in (301,302,303,307,308):
                        target=validate(urljoin(url,r.headers["location"]))
                        redirects.append({"from":url,"to":target,"status":r.status_code})
                        if not external and urlsplit(target).hostname not in hosts: raise ValueError("External redirect disabled")
                        url=target; continue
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
                    return page.url,await page.content(),actions
                finally: await browser.close()
        while queue and len(seen)<limit:
            url,d=queue.pop(0)
            if url in seen: continue
            seen.add(url); t=time.monotonic()
            try:
                final,data,ctype=await fetch(url)
                record={"input_url":url,"final_url":final,"depth":d,"http_status":200,"method":"httpx","actions":[]}
                if "pdf" in ctype or data.startswith(b"%PDF"):
                    import fitz
                    with fitz.open(stream=data,filetype="pdf") as doc:
                        record["full_text"]="\n".join(pg.get_text() for pg in doc)
                elif "html" in ctype:
                    soup=BeautifulSoup(data,"html.parser")
                    if dynamic:
                        try:
                            new,html,actions=await render(final)
                            if new!=final: redirects.append({"from":final,"to":new,"status":"browser"})
                            final=new; soup=BeautifulSoup(html,"html.parser")
                            record.update(final_url=final,method="playwright",actions=actions)
                        except Exception as e: errors.append({"url":final,"stage":"browser","error":str(e)})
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
                        if d<depth and (external or urlsplit(target).hostname in hosts) and target not in seen and len(queue)<limit*10:
                            queue.append((target,d+1))
                    for x in soup.select("script,style,nav,footer,header,aside,noscript"): x.decompose()
                    main=soup.select_one("main,article") or soup
                    record["paragraphs"]=[x.get_text(" ",strip=True) for x in main.select("p")]
                    record["full_text"]=main.get_text("\n",strip=True)
                else: raise ValueError("Unsupported content type: "+ctype)
                digest=hashlib.sha256(record["full_text"].encode()).hexdigest()
                record.update(content_hash=digest,duplicate=digest in hashes,seconds=round(time.monotonic()-t,3))
                hashes.add(digest); pages.append(record)
                print("OK",final)
            except Exception as e:
                errors.append({"url":url,"stage":"fetch","error":str(e)})
                print("FAILED",url,str(e))
    out=Path("output"); out.mkdir(exist_ok=True)
    result={"input_urls":seeds,"statistics":{"attempted":len(seen),"scraped":len(pages),"errors":len(errors),"redirects":len(redirects),"seconds":round(time.monotonic()-start,3)},"pages":pages,"redirect_history":redirects,"errors":errors}
    for name,obj in [("scraping_details",result),("discovered_links",links),("redirect_history",redirects),("scraping_errors",errors)]:
        (out/(name+".json")).write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding="utf-8")
    (out/"extracted_content.txt").write_text("\n\n".join(x["final_url"]+"\n"+x["full_text"] for x in pages if not x["duplicate"]),encoding="utf-8")
    print("Saved:",out.resolve())
if __name__=="__main__": asyncio.run(main())
