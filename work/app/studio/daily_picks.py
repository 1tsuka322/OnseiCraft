"""Local catalogue, rules and persistence for Daily Picks."""
import base64
import binascii
import hashlib
import ipaddress
import json
import math
import os
import random
import re
import tempfile
import unicodedata
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit


RJ = re.compile(r"RJ[0-9]{6,8}", re.IGNORECASE)
JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
PAGE_SIZE = 50
DISCOVERY_ATTEMPTS = 5
HIGH_SCORE = 4.0
AGE_LABELS = {"general": "全年龄", "r15": "R15", "adult": "R18"}
AGE_LEVELS = frozenset(AGE_LABELS)
COVER_BLUR_MODES = {"adult": "仅保护 R18", "all": "全部保护", "off": "关闭保护"}
AGE_CODES = {1: "general", 2: "r15", 3: "adult"}
AGE_FIELDS = ("age_category_string", "age_category", "nsfw")
LIBRARY_SCHEMA = 2
PROGRESS = {
    "marked": ("想听清单", 4), "listening": ("在听", 5),
    "listened": ("已听", 1), "replay": ("重听", 5), "postponed": ("暂缓", 1),
}
GENERIC_TAGS = {"asmr", "全年龄", "全年齢", "成人向", "18禁", "r18", "r-18",
                "音声作品", "ボイス", "日本語", "日语", "中文", "同人", "その他", "其他"}


class PicksError(Exception):
    """A user-facing service or data failure."""


class NetworkError(PicksError):
    pass


class HttpError(NetworkError):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


class AuthError(PicksError):
    pass


def clean_name(value):
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def blacklist_names(values):
    if isinstance(values, str):
        values = split_names(values)
    if not isinstance(values, (list, tuple)):
        return []
    names = {}
    for name in values:
        key = clean_name(name)
        if isinstance(name, str) and key:
            names.setdefault(key, name.strip())
    return list(names.values())


def split_names(text):
    return re.split(r"[,，\n]", text)


def allowed_ages(values):
    if not isinstance(values, (list, tuple)):
        return list(AGE_LABELS)
    return [age for age in AGE_LABELS if age in values] or list(AGE_LABELS)


def parse_origin(value):
    value = value.strip()
    try:
        if any(ch.isspace() or ord(ch) < 32 or ch in "\\?#@" for ch in value):
            raise ValueError
        parts = urlsplit(value)
        port = parts.port
        if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
            raise ValueError
        host = parts.hostname.rstrip(".").lower()
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            host = host.encode("idna").decode("ascii")
            if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                       for label in host.split(".")):
                raise ValueError
        else:
            host = f"[{addr.compressed}]" if addr.version == 6 else addr.compressed
    except (ValueError, UnicodeError):
        raise PicksError("请填写完整的 HTTPS 地址（仅主机和可选端口）。") from None
    return f"https://{host}:{port}" if port is not None and port != 443 else f"https://{host}"


def source_addresses(web_base, api_bases):
    if not isinstance(web_base, str) or not isinstance(api_bases, (list, tuple)) or not all(
            isinstance(value, str) for value in api_bases):
        raise PicksError("源配置需要一个主站地址字符串和一个 API 地址数组。")
    return {"web_base": parse_origin(web_base) if web_base.strip() else "",
            "api_bases": list(dict.fromkeys(parse_origin(value) for value in api_bases if value.strip()))}


def encode_source(web_base, api_bases):
    payload = json.dumps(source_addresses(web_base, api_bases), separators=(",", ":")).encode("utf-8")
    value = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    if len(value) > 16384:
        raise PicksError("源地址过多，无法生成短配置串。")
    return value


def decode_source(value):
    value = value.strip()
    if not value or len(value) > 16384:
        raise PicksError("请输入有效长度的源配置。")
    try:
        if value.startswith("{"):
            payload = json.loads(value)
        else:
            encoded = "".join(value.split())
            payload = json.loads(base64.b64decode(encoded + "=" * (-len(encoded) % 4),
                                                   altchars=b"-_", validate=True).decode("utf-8"))
    except (ValueError, binascii.Error, RecursionError):
        raise PicksError("源配置格式有误，请粘贴 JSON 或 Base64 配置串。") from None
    if not isinstance(payload, dict) or not {"web_base", "api_bases"} <= payload.keys():
        raise PicksError("源配置需包含 web_base 与 api_bases。")
    return source_addresses(payload["web_base"], payload["api_bases"])


def api_candidates(cfg):
    if not cfg["source_confirmed"]:
        return []
    if cfg["api_bases"]:
        return list(cfg["api_bases"])
    web = cfg["web_base"]
    if not web:
        return []
    parts = urlsplit(web)
    host = parts.hostname
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if "." in host:
            # Keep the configured site boundary and strip the conventional web alias.
            api = f"https://api.{host.removeprefix('www.').removeprefix('api.')}"
            if api != web:
                return [web, api]
    return [web]


def has_source(cfg):
    return cfg["source_confirmed"] and bool(cfg["web_base"] or cfg["api_bases"])


def parse_proxy(value):
    value = value.strip()
    if not value:
        return None
    try:
        parts = urlsplit(value)
        valid = (parts.scheme in ("http", "socks5", "socks5h") and parts.hostname
                 and parts.port and parts.path in ("", "/") and not parts.query
                 and not parts.fragment and not any(ch.isspace() for ch in parts.netloc))
    except ValueError:
        valid = False
    if not valid:
        raise PicksError("请填写 HTTP 或 SOCKS5 代理，例如 http://proxy.example:8080。")
    return parts


def parse_token(value):
    value = value.strip()
    if value.startswith('"') and value.endswith('"'):
        value = value[1:-1].strip()
    if value.startswith("__q_strn|"):
        value = value.removeprefix("__q_strn|").strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    if value and not JWT.fullmatch(value):
        raise PicksError("请粘贴完整的 jwt-token。")
    return value


def configuration(values=None):
    values = values if isinstance(values, dict) else {}
    mirrors = values.get("api_bases", [])
    if isinstance(mirrors, str):
        mirrors = mirrors.splitlines()
    source = source_addresses(values.get("web_base", ""), mirrors)
    proxy = str(values.get("proxy", "")).strip()
    parse_proxy(proxy)
    cover_blur = values.get("cover_blur")
    return {
        **source,
        "source_confirmed": values.get("source_confirmed", True) is True and bool(
            source["web_base"] or source["api_bases"]),
        "proxy": proxy,
        "token": parse_token(str(values.get("token") or "")),
        "username": str(values.get("username") or ""),
        "auth_mode": values.get("auth_mode") if values.get("auth_mode") == "password" else "token",
        "blacklist": blacklist_names(values.get("blacklist")),
        "title_blacklist": blacklist_names(values.get("title_blacklist")),
        "allowed_ages": allowed_ages(values.get("allowed_ages")),
        "filter_library": bool(values.get("filter_library")),
        "cover_blur": cover_blur if isinstance(cover_blur, str) and cover_blur in COVER_BLUR_MODES else "adult",
        "protect_card_text": values.get("protect_card_text", True) is not False,
    }


def write_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(data)
            file.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def save_json(path, value):
    write_atomic(path, json.dumps(value, ensure_ascii=False, indent=1).encode("utf-8"))


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class KikoeruClient:
    """HTTP JSON adapter with an injected bounded transport."""

    def __init__(self, cfg, transport):
        self.cfg = cfg
        self.transport = transport
        self.preferred = None
        self.inactive = set()

    def request(self, path, params=None, *, private=False, body=None, validate=None):
        mirrors = api_candidates(self.cfg)
        if not mirrors:
            raise PicksError("请先在设置中添加外部源。")
        if private and not self.cfg["token"]:
            raise AuthError("请先在设置中登录或粘贴 jwt-token。")
        headers = {"Accept": "application/json", "User-Agent": "OnseiCraft Daily Picks"}
        if self.cfg["web_base"]:
            headers.update(Origin=self.cfg["web_base"], Referer=self.cfg["web_base"] + "/")
        if private:
            headers["Authorization"] = "Bearer " + self.cfg["token"]
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        query = "?" + urlencode(params) if params else ""
        if self.preferred:
            mirrors = [self.preferred] + [base for base in mirrors if base != self.preferred]
        failure = None
        for base in mirrors:
            if base in self.inactive:
                continue
            try:
                raw = self.transport.get_bytes(base + path + query, headers, data)
                result = json.loads(raw)
                if validate is not None:
                    result = validate(result)
            except HttpError as exc:
                if exc.status == 401 and (private or body is not None):
                    raise AuthError("登录资料无效或已过期，请检查账号或更新 jwt-token。") from None
                if 400 <= exc.status < 500 and exc.status not in {403, 404, 408, 425, 429}:
                    raise
                failure = exc
                if exc.status != 404:
                    self.inactive.add(base)
            except (NetworkError, ValueError) as exc:
                failure = exc
                self.inactive.add(base)
            except PicksError as exc:
                failure = exc
            else:
                self.preferred = base
                return result
        if isinstance(failure, HttpError) and failure.status == 403 and (private or body is not None):
            raise AuthError("服务器拒绝鉴权，请检查登录资料、镜像或代理。") from None
        if isinstance(failure, AuthError):
            raise failure
        raise NetworkError("API 镜像暂不可用，请检查网络、镜像或代理设置。") from failure

    def login(self, username, password):
        def token_from(result):
            if isinstance(result, dict):
                user = result.get("user")
                token = result.get("token") or result.get("access_token")
                if not token and isinstance(user, dict):
                    token = user.get("token")
                if token and (parsed := parse_token(str(token))):
                    return parsed
            raise AuthError("登录响应没有返回有效的 JWT。")

        return self.request("/api/auth/me", body={"name": username, "password": password}, validate=token_from)

    def pages(self, path, keys, params=None):
        seen_pages = set()
        page = 1
        while True:
            payload, rows = self.request(path, {**(params or {}), "page": page, "pageSize": PAGE_SIZE},
                                         private=True, validate=lambda value: (value, payload_rows(value, keys)))
            if not rows:
                break
            marker = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).digest()
            if marker in seen_pages:
                raise PicksError("接口重复返回同一页，已保留上次完整同步结果。")
            seen_pages.add(marker)
            yield from rows
            pagination = payload.get("pagination") if isinstance(payload, dict) else None
            pagination = pagination if isinstance(pagination, dict) else {}
            current = integer(pagination.get("currentPage", pagination.get("page")))
            if current is not None and current != page:
                raise PicksError("接口返回的页码与请求不符，已保留上次完整同步结果。")
            page_size = max(1, integer(pagination.get("pageSize")) or PAGE_SIZE)
            page_count = integer(pagination.get("pageCount", pagination.get("totalPages")))
            total = integer(pagination.get("totalCount"))
            if page_count is None and total is not None:
                page_count = math.ceil(total / page_size)
            if (page_count is not None and page >= page_count) or (
                    page_count is None and len(rows) < page_size):
                break
            page += 1

    def search(self, term, exclusions, ages=AGE_LEVELS):
        return self._find(1, "rate_average_2dp", term, exclusions, ages)

    def high_scores(self, page, order, exclusions=(), ages=AGE_LEVELS):
        return self._find(page, order, None, exclusions, ages)

    def _find(self, page, order, term, exclusions, ages):
        params = {"order": order, "sort": "desc", "page": page, "pageSize": PAGE_SIZE}
        paths = list(dict.fromkeys((search_path(term, exclusions, ages),
                                    search_path(term, (), ages), search_path(term, ()))))
        for path in paths:
            try:
                return self.request(path, params, validate=lambda value: payload_rows(value, ("works",)))
            except HttpError as exc:
                if path == paths[-1] or exc.status not in (400, 422):
                    raise

    def tag_catalogue(self):
        try:
            rows = self.request("/api/tags", private=bool(self.cfg["token"]),
                                validate=lambda value: payload_rows(value, ("tags",)))
            names = catalogue_names(tags({"tags": rows}))
            if names:
                return {"source": "tags", "names": names}
        except PicksError:
            pass
        # Anonymous clients may receive 401 from /api/tags. Use real public work tags.
        names = []
        for age in AGE_LABELS:
            try:
                rows = self.high_scores(1, "review_count", ages=(age,))
            except PicksError:
                if not names:
                    raise
                break
            names.extend(pair for row in rows for pair in tags(row))
        return {"source": "works", "names": catalogue_names(names)}


def integer(value):
    try:
        return int(value) if value is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def payload_rows(payload, keys):
    if isinstance(payload, dict):
        payload = next((payload[key] for key in keys if isinstance(payload.get(key), list)), None)
    if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
        raise PicksError("服务器返回的列表格式有误。")
    return payload


def search_path(term, blacklist, ages=AGE_LEVELS):
    def safe(name):
        return name and "$" not in name and not any(ord(ch) < 32 for ch in name)

    expressions = [f"${term[0]}:{term[1]}$"] if term else []
    if len(ages) == 1:
        expressions.append(f"$age:{next(iter(ages))}$")
    else:
        expressions.extend(f"$-age:{age}$" for age in AGE_LABELS if age not in ages)
    query = quote(" ".join(expressions), safe="")
    for entry in blacklist:
        if not safe(entry):
            continue
        suffix = quote((" " if query else "") + f"$-tag:{entry}$", safe="")
        if len("/api/search/") + len(query) + len(suffix) > 1200:
            break
        query += suffix
    return "/api/search/" + query if query else "/api/works"


def identities(work):
    ids = set(work.get("aliases") or ())
    for key in ("id", "source_id"):
        value = str(work.get(key) if work.get(key) is not None else "").strip()
        if value:
            if key == "id" and value.isascii() and value.isdecimal():
                value = value.lstrip("0") or "0"
            ids.add(f"{key}:{value.casefold()}")
    return ids


def localized_tag(tag):
    translations = tag.get("i18n") or {}
    translation = translations.get("zh-cn") if isinstance(translations, dict) else None
    return str((translation or {}).get("name") or "") if isinstance(translation, dict) else ""


def tags(work):
    for tag in work.get("tags") or []:
        if isinstance(tag, dict):
            raw = str(tag.get("name") or "").strip()
            localized = localized_tag(tag).strip()
            if raw or localized:
                yield raw, localized


def catalogue_names(pairs):
    by_name = {}
    for raw, localized in pairs:
        name = raw or localized
        key = clean_name(name)
        if key and (key not in by_name or (localized and not by_name[key][1])):
            by_name[key] = [name, localized]
    return sorted(by_name.values(), key=lambda pair: clean_name(pair[1] or pair[0]))


def voice_names(work):
    for actor in work.get("vas") or []:
        name = actor.get("name") if isinstance(actor, dict) else actor
        if isinstance(name, str) and name.strip():
            yield name.strip()


def blocked(work, blacklist):
    return any(clean_name(name) in blacklist for pair in tags(work) for name in pair if name)


def age_options(work):
    raw_age = clean_name(work.get("age_category_string"))
    category = "adult" if raw_age == "r18" else raw_age
    if category in AGE_LEVELS:
        return frozenset((category,))
    number = work.get("age_category")
    category = AGE_CODES.get(integer(number)) if isinstance(number, (int, str)) and not isinstance(number, bool) else None
    if category:
        return frozenset((category,))
    adult = work.get("nsfw")
    if adult is True:
        return frozenset(("adult",))
    if adult is False:
        # The API marks both general and R15 works as non-NSFW.
        return frozenset(("general", "r15"))
    return AGE_LEVELS


class Screening:
    def __init__(self, cfg):
        self.ages = frozenset(cfg["allowed_ages"])
        self.tags = {clean_name(tag) for tag in cfg["blacklist"]}
        self.titles = {clean_name(keyword) for keyword in cfg["title_blacklist"]}

    def rejects(self, work):
        if not age_options(work) <= self.ages or blocked(work, self.tags):
            return True
        title = clean_name(work.get("title"))
        return any(keyword in title for keyword in self.titles)


def compact_work(raw):
    work = raw.get("work") if isinstance(raw.get("work"), dict) else raw
    item = {k: work[k] for k in ("id", "source_id", "title", "mainCoverUrl",
                                "tags", "vas", "rate_average_2dp", *AGE_FIELDS) if k in work}
    item["progress"] = raw.get("progress") or work.get("progress")
    return item


def sync_library(client):
    reviews = list(client.pages("/api/review", ("works", "items", "favorites")))
    playlists = {}
    for item in client.pages("/api/playlist/get-playlists", ("playlists",), {"filterBy": "all"}):
        if item.get("id") is None or not str(item["id"]).strip():
            raise PicksError("歌单缺少作品列表所需的编号，已保留上次完整同步结果。")
        playlists[str(item["id"])] = None
    records = [dict(compact_work(row), collection="review") for row in reviews]
    for pid in playlists:
        rows = client.pages("/api/playlist/get-playlist-works", ("works",), {"id": pid})
        records.extend(dict(compact_work(row), collection="playlist") for row in rows)
    if any(not identities(record) for record in records):
        raise PicksError("收藏或歌单中有作品缺少编号，已保留上次完整同步结果。")
    return {"schema": LIBRARY_SCHEMA, "works": merge_library(records), "review_count": len(reviews),
            "playlist_count": len(playlists), "day": date.today().isoformat()}


def merge_library(records):
    # Index both identifiers, including the aliases of duplicate records.
    by_alias = {}
    groups = {}
    for index, record in enumerate(records):
        aliases = identities(record)
        if not aliases:
            continue
        existing = sorted({by_alias[alias] for alias in aliases if alias in by_alias})
        group = existing[0] if existing else index
        merged = groups.get(group, record.copy())
        for other in [groups.pop(key) for key in existing[1:]] + [record]:
            aliases |= identities(other)
            for field, value in other.items():
                if field == "nsfw" and type(value) is bool and merged.get(field) is None:
                    merged[field] = value
                elif field != "nsfw" and value and not merged.get(field):
                    merged[field] = value
        aliases |= identities(merged)
        merged["aliases"] = sorted(aliases)
        groups[group] = merged
        for alias in aliases:
            by_alias[alias] = group
    return list(groups.values())


def weighted_take(rng, candidates, limit):
    remaining = list(candidates)
    chosen = []
    while remaining and len(chosen) < limit:
        pick = rng.choices(range(len(remaining)), [weight for _, weight in remaining])[0]
        chosen.append(remaining.pop(pick)[0])
    return chosen


def favorite_terms(works, blacklist, rng):
    weights = Counter()
    for work in works:
        weight = PROGRESS.get(str(work.get("progress")), ("", 1))[1]
        features = {((raw or localized), localized or raw) for raw, localized in tags(work)
                    if all(clean_name(name) not in blacklist | GENERIC_TAGS for name in (raw, localized))}
        candidates = [("tag", raw, label) for raw, label in features]
        candidates.extend(("va", name, name) for name in set(voice_names(work)))
        for candidate in candidates:
            if "$" not in candidate[1] and not any(ord(ch) < 32 for ch in candidate[1]):
                weights[candidate] += weight
    best = weights.most_common(10)
    return weighted_take(rng, best, rng.choice((2, 3)))


def score(work):
    try:
        value = float(work.get("rate_average_2dp") or 0)
    except (ValueError, TypeError):
        return 0
    return (value / 100 if value > 5 else value) if math.isfinite(value) else 0


def card_work(work):
    return bool(RJ.fullmatch(str(work.get("source_id") or "")) and work.get("title"))


def with_reason(work, reason):
    return dict(work, reason=reason)


def recommend(client, cfg, library, recent, retained=None, rng=None):
    rng = rng or random.Random()
    screening = Screening(cfg)
    works = library.get("works", [])
    owned = {alias: work for work in works for alias in identities(work)}
    retained = retained or {}
    used = set()

    def keep(items, *, inside, excluded):
        selected = []
        for work in items:
            aliases = identities(work)
            in_library = not aliases.isdisjoint(owned)
            if not card_work(work) or in_library != inside or aliases & (used | excluded):
                continue
            if (not inside or cfg["filter_library"]) and screening.rejects(work):
                continue
            selected.append(work)
            used.update(aliases)
        return selected

    inside_candidates = []
    for work in retained.get("inside", []):
        current = next((owned[alias] for alias in sorted(identities(work)) if alias in owned), {})
        # Older cached cards omitted age metadata. Use the refreshed index where available.
        metadata = {field: current[field] for field in AGE_FIELDS if current.get(field) is not None}
        inside_candidates.append(dict(work, **metadata))
    inside = keep(inside_candidates, inside=True, excluded=set())
    outside = keep(retained.get("outside", []), inside=False, excluded=set())
    for exclude in (recent, set()):
        eligible = []
        for work in works:
            if not card_work(work) or identities(work) & (used | exclude):
                continue
            if cfg["filter_library"] and screening.rejects(work):
                continue
            fallback = "歌单重温" if work.get("collection") == "playlist" else "收藏重温"
            label, weight = PROGRESS.get(str(work.get("progress")), (fallback, 1))
            eligible.append((with_reason(work, label), weight))
        inside.extend(keep(weighted_take(rng, eligible, 5 - len(inside)), inside=True, excluded=exclude))

    warnings = []
    preferred = sum(work.get("reason") != "全站高分盲盒" for work in outside)
    terms = favorite_terms(works, screening.tags, rng) if len(outside) < 5 and preferred < 3 else []
    preferences = []
    for kind, value, label in terms:
        try:
            pool = [compact_work(row) for row in client.search((kind, value), cfg["blacklist"], screening.ages)]
        except PicksError as exc:
            warnings.append(str(exc))
            continue
        rng.shuffle(pool)
        reason = ("偏好标签 · " if kind == "tag" else "常听声优 · ") + label
        preferences.append((reason, pool))
    # Give each matched feature a slot before drawing more from the same search.
    for first_pass in (True, False):
        for reason, pool in preferences:
            if preferred >= 3 or len(outside) >= 5:
                break
            for work in pool:
                added = keep([with_reason(work, reason)], inside=False, excluded=recent)
                outside.extend(added)
                preferred += len(added)
                if (first_pass and added) or len(outside) >= 5 or preferred >= 3:
                    break

    has_filters = screening.ages != AGE_LEVELS or screening.tags or screening.titles
    pages = range(1, DISCOVERY_ATTEMPTS + 1) if has_filters else rng.sample(range(1, 21), DISCOVERY_ATTEMPTS)
    for page in pages:
        if len(outside) >= 5:
            break
        try:
            pool = [compact_work(row) for row in client.high_scores(
                page, "rate_average_2dp", cfg["blacklist"], screening.ages)]
        except PicksError as exc:
            warnings.append(str(exc))
            break
        rng.shuffle(pool)
        for work in pool:
            if not card_work(work) or score(work) < HIGH_SCORE:
                continue
            outside.extend(keep([with_reason(work, "全站高分盲盒")], inside=False, excluded=recent))
            if len(outside) >= 5:
                break
    return inside, outside, list(dict.fromkeys(warnings)) if len(outside) < 5 else []


class DailyCache:
    def __init__(self, root, cfg):
        # The effective origins also distinguish independent web-only sources.
        # Keep earlier explicit-mirror cache keys to retain their history.
        signature = json.dumps([cfg["token"], api_candidates(cfg)]).encode("utf-8")
        self.folder = Path(root) / hashlib.sha256(signature).hexdigest()[:24]
        self.library_path = self.folder / "my_library.json"
        self.daily_path = self.folder / "daily.json"
        self.day = date.today().isoformat()

    def library(self):
        data = read_json(self.library_path, {})
        return data if isinstance(data, dict) and isinstance(data.get("works"), list) else {}

    def current(self):
        days = self._daily_data()["days"]
        result = days.get(self.day)
        return result if (isinstance(result, dict) and isinstance(result.get("inside"), list)
                          and isinstance(result.get("outside"), list)) else None

    def _daily_data(self):
        data = read_json(self.daily_path, {})
        if not isinstance(data, dict):
            data = {}
        return {key: data[key] if isinstance(data.get(key), dict) else {} for key in ("days", "history")}

    def recent(self):
        cutoff = (date.fromisoformat(self.day) - timedelta(days=2)).isoformat()
        history = self._daily_data()["history"]
        return {alias for day, aliases in history.items() if cutoff <= day <= self.day and isinstance(aliases, list)
                for alias in aliases if isinstance(alias, str)}

    def save(self, result):
        old = self._daily_data()
        cutoff = (date.fromisoformat(self.day) - timedelta(days=2)).isoformat()
        history = {day: aliases for day, aliases in old.get("history", {}).items()
                   if cutoff <= day <= self.day}
        saved_today = history.get(self.day)
        seen = {alias for alias in saved_today if isinstance(alias, str)} if isinstance(saved_today, list) else set()
        for work in result["inside"] + result["outside"]:
            seen.update(identities(work))
        history[self.day] = sorted(seen)
        days = {day: value for day, value in old.get("days", {}).items() if cutoff <= day <= self.day}
        days[self.day] = result
        save_json(self.daily_path, {"days": days, "history": history})


def policy(cfg):
    screening = Screening(cfg)
    return {"ages": sorted(screening.ages), "tags": sorted(screening.tags),
            "titles": sorted(screening.titles), "filter_library": cfg["filter_library"]}


def load_picks(cache, client, cfg, mode):
    if not has_source(cfg):
        return None
    today = cache.current()
    if mode == "open" and today and today.get("policy") == policy(cfg):
        return today
    library = cache.library() if cfg["token"] else {}
    warnings = []
    if cfg["token"] and (mode == "sync" or library.get("schema") != LIBRARY_SCHEMA
                         or (mode == "open" and library.get("day") != cache.day)):
        try:
            library = sync_library(client)
            save_json(cache.library_path, library)
        except PicksError as exc:
            warnings.append(str(exc))
            if not library:
                return {"day": cache.day, "policy": policy(cfg), "inside": [], "outside": [],
                        "review_count": 0, "playlist_count": 0, "warnings": warnings}
    retained = today if mode in ("filter", "open") else None
    inside, outside, discovery_warnings = recommend(client, cfg, library, cache.recent(), retained)
    result = {"day": cache.day, "policy": policy(cfg), "inside": inside, "outside": outside,
              "review_count": library.get("review_count", 0), "playlist_count": library.get("playlist_count", 0),
              "warnings": list(dict.fromkeys(warnings + discovery_warnings))}
    # A failed discovery can be retried on the next open.
    if mode == "filter" or outside or not discovery_warnings:
        cache.save(result)
    return result
