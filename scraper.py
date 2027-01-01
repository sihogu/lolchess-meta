"""
Scrape all deck data from lolchess.gg/meta and /meta?pbe=true.
Data is extracted from NEXT_DATA JSON (no browser needed for most data).
"""
import requests, json, re, os, time, threading, atexit
from concurrent.futures import ThreadPoolExecutor, as_completed

headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}

os.makedirs("data", exist_ok=True)

# Shared headless browser for the playwright fallback (main thread only).
_pw = None


def _fetch_requests(url, timeout):
    r = requests.get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.text


def _fetch_curl_cffi(url, timeout):
    from curl_cffi import requests as crequests
    r = crequests.get(url, headers={"Accept-Language": "ko-KR,ko;q=0.9"},
                      impersonate="chrome", timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"status={r.status_code}")
    return r.text


def _fetch_playwright(url, timeout):
    global _pw
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("playwright fetch requires the main thread")
    if _pw is None:
        from playwright.sync_api import sync_playwright
        p = sync_playwright().start()
        _pw = (p, p.chromium.launch(headless=True))
    _, browser = _pw
    page = browser.new_page(user_agent=headers["User-Agent"],
                            extra_http_headers={"Accept-Language": headers["Accept-Language"]})
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
        status = resp.status if resp else None
        if status != 200:
            raise RuntimeError(f"status={status}")
        return page.content()
    finally:
        page.close()


def _close_playwright():
    global _pw
    if _pw is not None:
        p, browser = _pw
        browser.close()
        p.stop()
        _pw = None


atexit.register(_close_playwright)


def fetch_page(url, timeout=30, retries=2, allow_browser=True):
    """Fetch HTML, falling back to browser-level clients on 403/blocked.

    Tries plain requests, then curl_cffi (Chrome TLS impersonation), then a
    real headless Chromium. Records the winning method on fetch_page.last_method.
    Raises RuntimeError with context when every method fails.
    """
    errors = []
    for attempt in range(1, retries + 1):
        try:
            fetch_page.last_method = "requests"
            return _fetch_requests(url, timeout)
        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else None
            errors.append(f"requests: {e}")
            if status in (403, 404):
                break  # not retryable; try the next method
            print(f"  [fetch] requests attempt {attempt}/{retries} failed for {url}: {e}")
            time.sleep(3 * attempt)
        except requests.RequestException as e:
            errors.append(f"requests: {e}")
            print(f"  [fetch] requests attempt {attempt}/{retries} failed for {url}: {e}")
            time.sleep(3 * attempt)
    try:
        fetch_page.last_method = "curl_cffi"
        text = _fetch_curl_cffi(url, timeout)
        print(f"  [fetch] {url} via curl_cffi")
        return text
    except ImportError:
        errors.append("curl_cffi: not installed")
    except Exception as e:
        errors.append(f"curl_cffi: {e}")
    if allow_browser:
        try:
            fetch_page.last_method = "playwright"
            text = _fetch_playwright(url, timeout)
            print(f"  [fetch] {url} via playwright")
            return text
        except Exception as e:
            errors.append(f"playwright: {e}")
    else:
        errors.append("playwright: skipped (worker thread)")
    raise RuntimeError(f"GET {url} failed ({'; '.join(errors)})")


fetch_page.last_method = "requests"


def extract_next_data(html, url):
    """Parse __NEXT_DATA__ JSON. Raises RuntimeError with diagnostics on failure."""
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.DOTALL)
    if not match:
        title = re.search(r"<title>(.*?)</title>", html, re.DOTALL)
        title = title.group(1).strip()[:120] if title else "?"
        raise RuntimeError(
            f"__NEXT_DATA__ not found in {url} (bytes={len(html)}, title={title!r}). "
            "The page structure may have changed or the request was blocked."
        )
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"__NEXT_DATA__ JSON parse failed for {url}: {e}")


def extract_season_info(queries):
    """Read the current season and patch version shown on the meta page.

    Season comes from the champion refs ('set19' -> '19'); the version comes
    from the guide label ('v19.2b (시즌 19)' -> 'v19.2b'). Missing values are
    returned as None so the site omits them instead of showing stale ones.
    """
    season = re.search(r"\d+", str(queries[0]['state']['data'].get('season') or ''))
    version = None
    for guide in queries[3]['state']['data'].get('guides') or []:
        m = re.match(r"v\d+\.\d+\w*", guide.get('name') or '')
        if guide.get('key') == 'live' and m:
            version = m.group(0)
    return {'season': season.group(0) if season else None, 'version': version}


def scrape_meta(pbe=False):
    label = "PBE" if pbe else "메타"
    meta_url = "https://lolchess.gg/meta" + ("?pbe=true" if pbe else "")
    output_file = "data/decks_pbe.json" if pbe else "data/decks.json"

    print(f"\n{'='*50}")
    print(f"Fetching {label} meta page: {meta_url}")
    html = fetch_page(meta_url)
    browser_mode = (fetch_page.last_method == "playwright")
    if browser_mode:
        print("  [fetch] plain HTTP blocked; using headless browser for this run")
    meta_next = extract_next_data(html, meta_url)
    try:
        queries = meta_next['props']['pageProps']['dehydratedState']['queries']
    except KeyError as e:
        raise RuntimeError(f"dehydratedState.queries missing in {meta_url}: {e}")
    if len(queries) < 4:
        keys = [q.get('queryKey') for q in queries]
        raise RuntimeError(f"expected >=4 queries in {meta_url}, got {len(queries)}: {keys}")

    info = extract_season_info(queries)
    print(f"Season info: {info}")
    info_file = "data/info_pbe.json" if pbe else "data/info.json"
    with open(info_file, 'w', encoding='utf-8') as f:
        json.dump(info, f)

    champ_refs = {c['key']: c for c in queries[0]['state']['data']['champions']}
    trait_refs = {t['key']: t for t in queries[1]['state']['data']['traits']}
    item_refs_list = queries[2]['state']['data']['items']
    item_refs = {i['key']: i for i in item_refs_list}

    guide_data = queries[3]['state']['data']
    all_guide_decks = guide_data.get('guideDecks') or []
    print(f"Found {len(all_guide_decks)} guide decks")
    if not all_guide_decks:
        print(f"No {label} guide decks available; saving empty list to {output_file}")
        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump([], f)
        return []

    # Fetch augment refs from first guide page
    print("Fetching augment refs from guide page...")
    guide_url_0 = f"https://lolchess.gg/builder/guide/{all_guide_decks[0]['teamBuilderKey']}?type=guide"
    html2 = fetch_page(guide_url_0)
    guide_next = extract_next_data(html2, guide_url_0)
    try:
        guide_queries = guide_next['props']['pageProps']['dehydratedState']['queries']
        refs = guide_queries[1]['state']['data']['refs']
        aug_refs = {a['key']: a for a in refs['augments']}
    except (KeyError, IndexError) as e:
        raise RuntimeError(f"augment refs missing in {guide_url_0}: {e}")
    print(f"Loaded {len(aug_refs)} augment refs")

    decks = []
    for deck in all_guide_decks:
        # Some seasons list a summary entry (유물별 챔피언 요약) that is not a deck
        if '챔피언 요약' in deck['name']:
            continue
        key = deck['teamBuilderKey']
        name = deck['name']
        cost = deck.get('cost', 0)
        tag = deck.get('tag', '')
        tier = deck.get('tier') or ''
        slots = deck['data']['slots']
        augments_keys = deck['data'].get('augments', [])

        guide_url = f"https://lolchess.gg/builder/guide/{key}?type=guide"

        board = {}
        for slot in slots:
            idx = slot['index']
            champ_key = slot['champion']
            champ = champ_refs.get(champ_key, {})
            items_data = []
            for item_key in slot.get('items', []):
                item = item_refs.get(item_key, {})
                if item:
                    items_data.append({
                        'key': item_key,
                        'name': item.get('name', item_key),
                        'imageUrl': item.get('imageUrl', '')
                    })
            board[idx] = {
                'champion_key': champ_key,
                'champion_name': champ.get('name', champ_key),
                'champion_img': champ.get('imageUrl', ''),
                'star': slot.get('star', 1),
                'items': items_data
            }

        augments = []
        for aug_key in augments_keys:
            aug = aug_refs.get(aug_key, {})
            augments.append({
                'key': aug_key,
                'name': aug.get('name', aug_key),
                'imageUrl': aug.get('imageUrl', '')
            })

        component_counts = {}
        for slot in slots:
            for item_key in slot.get('items', []):
                item = item_refs.get(item_key, {})
                if not item:
                    continue
                comps = item.get('compositions', [])
                if comps:
                    for c in comps:
                        component_counts[c] = component_counts.get(c, 0) + 1
                elif item.get('isFromItem'):
                    component_counts[item_key] = component_counts.get(item_key, 0) + 1

        all_items = []
        for comp_key, cnt in sorted(component_counts.items(), key=lambda x: -x[1]):
            item = item_refs.get(comp_key, {})
            if item:
                all_items.append({
                    'key': comp_key,
                    'name': item.get('name', comp_key),
                    'imageUrl': item.get('imageUrl', ''),
                    'count': cnt
                })

        sorted_slots = sorted(slots, key=lambda s: s['index'])
        champions_E = []
        for slot in sorted_slots:
            champ_key = slot['champion']
            champ = champ_refs.get(champ_key, {})
            slot_items = []
            for item_key in slot.get('items', []):
                item = item_refs.get(item_key, {})
                if item:
                    slot_items.append({
                        'key': item_key,
                        'name': item.get('name', item_key),
                        'imageUrl': item.get('imageUrl', '')
                    })
            champions_E.append({
                'key': champ_key,
                'name': champ.get('name', champ_key),
                'imageUrl': champ.get('imageUrl', ''),
                'star': slot.get('star', 1),
                'items': slot_items
            })

        decks.append({
            'key': key,
            'name': name,
            'cost': cost,
            'tag': tag,
            'tier': tier,
            'guide_url': guide_url,
            'board': board,
            'augments': augments,
            'items': all_items,
            'champions': champions_E,
        })

    print(f"Processed {len(decks)} decks")

    # Fetch LV.5 champion data (parallel)
    print("Fetching LV.5 champion data from guide pages...")

    def fetch_lv5_champs(deck, champ_refs, headers, allow_browser=False):
        try:
            html = fetch_page(deck['guide_url'], retries=2, allow_browser=allow_browser)
            data = extract_next_data(html, deck['guide_url'])
            queries = data['props']['pageProps']['dehydratedState']['queries']
            lv5 = queries[0]['state']['data'].get('lv5TeamBuilder', {}) if queries else {}
            champs = []
            for slot in lv5.get('slots', []):
                champ_key = slot.get('champion')
                if champ_key:
                    champ = champ_refs.get(champ_key, {})
                    champs.append({
                        'key': champ_key,
                        'name': champ.get('name', champ_key),
                        'imageUrl': champ.get('imageUrl', '')
                    })
            return deck['key'], champs
        except Exception as e:
            print(f"  ERROR {deck['key']}: {e}")
            return deck['key'], []

    lv5_map = {}
    if browser_mode:
        # Playwright pages must stay on the main thread: fetch sequentially.
        for i, deck in enumerate(decks):
            key, champs = fetch_lv5_champs(deck, champ_refs, headers, allow_browser=True)
            lv5_map[key] = champs
            print(f"  [{i+1}/{len(decks)}] {key}: {len(champs)} champs")
    else:
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = {executor.submit(fetch_lv5_champs, d, champ_refs, headers): d['key'] for d in decks}
            done = 0
            for future in as_completed(futures):
                key, champs = future.result()
                lv5_map[key] = champs
                done += 1
                print(f"  [{done}/{len(decks)}] {key}: {len(champs)} champs")

    for deck in decks:
        deck['lv5_champions'] = lv5_map.get(deck['key'], [])

    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(decks, f, ensure_ascii=False, indent=2)
    print(f"Saved to {output_file}")

    return decks


decks_regular = scrape_meta(pbe=False)
decks_pbe = scrape_meta(pbe=True)

if decks_regular:
    print(f"\n=== Sample 메타 deck: {decks_regular[0]['name']} ===")
    print(f"Guide URL: {decks_regular[0]['guide_url']}")
else:
    print("\n=== No 메타 decks ===")
if decks_pbe:
    print(f"\n=== Sample PBE deck: {decks_pbe[0]['name']} ===")
    print(f"Guide URL: {decks_pbe[0]['guide_url']}")
else:
    print("\n=== No PBE decks ===")
