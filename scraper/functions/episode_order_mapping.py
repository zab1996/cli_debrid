"""Every numbering of a show set to another episode order, joined by episode.

A show set to another order (DVD, absolute, a TMDB episode group;
cli_battery/app/episode_order.py) is named and stored in that order, but its
releases are numbered however their release group numbered them. Dragon Ball
Kai has at least four: TVDB aired (98/61), TVDB DVD (the library's), the US
Blu-ray (TMDB group "Blu-ray (International)", used by TABULARiA, BRAVERY)
and the Japanese groups' aired numbers. Its US "S02E01" is a Namek episode,
its Japanese "S02E01" a Buu-saga one.

So a Catalogue holds every numbering the show has: the show's own ('own'),
TVDB aired ('aired'), XEM scene numbers ('xem'), the other TVDB season types
('tvdb:<type>') and TMDB episode groups ('tmdb_group:<id>'). Each maps its
(season, episode) to the show's own (season, episode), joined by TVDB/TMDB
episode ID (TMDB IDs are bridged to TVDB ones), then by a unique TVDB
absolute number. An episode one numbering lacks just has no position there.

Which numbering a release uses is learnt per (show, release group) from the
numbers the group's releases carry: a group with an "S06E23" can't be using a
numbering whose season 6 has 18 episodes (release_numbering_store). A release
is then read through the numberings its group may use (resolve_release): the
three common ones first (own, aired, XEM), the others only when the group's
releases rule those out. When they disagree about the episode, the release
must name the episode's title, or it is rejected.

The library keeps the chosen order for naming and NFOs only; scraping and
matching go through here.
"""
import contextlib
import contextvars
import json
import logging
import os
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

Position = Tuple[int, int]

OWN = 'own'
AIRED = 'aired'
XEM = 'xem'
# The numberings a release is read through when its group says nothing else
COMMON = (OWN, AIRED, XEM)
MAX_SEARCHES = 3

# Which numbering the running scrape searches by (a numbering name), or None
# (a show on the default order, or a season-pack scrape: aired names).
_numbering_pass: contextvars.ContextVar = contextvars.ContextVar('episode_order_numbering_pass', default=None)


def current_numbering_pass() -> Optional[str]:
    return _numbering_pass.get()


@contextlib.contextmanager
def numbering_pass(name: Optional[str]):
    token = _numbering_pass.set(name)
    try:
        yield
    finally:
        _numbering_pass.reset(token)


def _title_words(text: str) -> List[str]:
    return [w for w in re.split(r'[^a-z0-9]+', (text or '').lower()) if w]


def title_confirms(release_title: str, episode_titles: Iterable[str]) -> bool:
    """True when the release names one of the episode's titles: every word of
    the title, in order, among the release's words. Titles of fewer than 3
    words ("Episode 5", "Rebirth") are too common to confirm anything."""
    words = _title_words(release_title)
    for ep_title in episode_titles:
        want = _title_words(ep_title)
        if len(want) < 3 or want[:1] == ['episode']:
            continue
        i = 0
        for w in words:
            if w == want[i]:
                i += 1
                if i == len(want):
                    return True
    return False


def _regular_episodes(seasons: Optional[Dict[Any, Any]]) -> Dict[Position, Dict[str, Any]]:
    out: Dict[Position, Dict[str, Any]] = {}
    for s_num, s_data in (seasons or {}).items():
        try:
            s_num = int(s_num)
        except (TypeError, ValueError):
            continue
        if s_num <= 0 or not isinstance(s_data, dict):
            continue
        for e_num, ep in (s_data.get('episodes') or {}).items():
            try:
                out[(s_num, int(e_num))] = ep if isinstance(ep, dict) else {}
            except (TypeError, ValueError):
                continue
    return out


def _absolute(ep: Dict[str, Any]) -> Optional[int]:
    try:
        value = int(ep.get('absolute') or ep.get('absolute_number') or 0)
    except (TypeError, ValueError):
        return None
    return value or None


def _is_tvdb_numbering(name: str) -> bool:
    return name in (OWN, AIRED, XEM) or name.startswith('tvdb:')


class Catalogue:
    """The show's numberings, each joined to its own (season, episode).

    numberings: {name: seasons dict}; must include AIRED. bridge: TMDB
    episode ID -> TVDB episode ID, for joining TMDB groups with TVDB orders.
    own_is_tvdb: whether the own order's absolute numbers are TVDB's.
    """

    def __init__(self, own_seasons: Optional[Dict[Any, Any]], numberings: Dict[str, Optional[Dict[Any, Any]]],
                 bridge: Optional[Dict[str, str]] = None, own_is_tvdb: bool = True,
                 labels: Optional[Dict[str, str]] = None):
        self.bridge = {str(k): str(v) for k, v in (bridge or {}).items() if k and v}
        reverse = {v: k for k, v in self.bridge.items()}
        self.labels = dict(labels or {})

        def keys(ep: Dict[str, Any]) -> Set[str]:
            out = set()
            tvdb, tmdb = ep.get('tvdb_id'), ep.get('tmdb_id')
            if tvdb:
                out.add(f"tvdb:{tvdb}")
                if str(tvdb) in reverse:
                    out.add(f"tmdb:{reverse[str(tvdb)]}")
            if tmdb:
                out.add(f"tmdb:{tmdb}")
                if str(tmdb) in self.bridge:
                    out.add(f"tvdb:{self.bridge[str(tmdb)]}")
            return out

        self.eps: Dict[str, Dict[Position, Dict[str, Any]]] = {OWN: _regular_episodes(own_seasons)}
        self.to_own: Dict[str, Dict[Position, Position]] = {OWN: {p: p for p in self.eps[OWN]}}

        by_key: Dict[str, Position] = {}
        by_abs: Dict[int, List[Position]] = {}
        for pos, ep in self.eps[OWN].items():
            for k in keys(ep):
                by_key.setdefault(k, pos)
            n = _absolute(ep) if own_is_tvdb else None
            if n:
                by_abs.setdefault(n, []).append(pos)

        for name, seasons in numberings.items():
            if name == OWN or not seasons:
                continue
            eps = _regular_episodes(seasons)
            mapped: Dict[Position, Position] = {}
            for pos, ep in eps.items():
                target = next((by_key[k] for k in sorted(keys(ep)) if k in by_key), None)
                if target is None and _is_tvdb_numbering(name):
                    n = _absolute(ep)
                    if n and len(by_abs.get(n, [])) == 1:
                        target = by_abs[n][0]
                if target is not None:
                    mapped[pos] = target
            self.eps[name] = eps
            self.to_own[name] = mapped

        self.from_own: Dict[str, Dict[Position, Position]] = {}
        for name, mapped in self.to_own.items():
            inverse: Dict[Position, Position] = {}
            for pos in sorted(mapped):
                inverse.setdefault(mapped[pos], pos)
            self.from_own[name] = inverse
        self.by_season: Dict[str, Dict[int, List[int]]] = {}
        for name, eps in self.eps.items():
            seasons_index: Dict[int, List[int]] = {}
            for s, e in sorted(eps):
                seasons_index.setdefault(s, []).append(e)
            self.by_season[name] = seasons_index
        self.own_counts = {s: len(es) for s, es in self.by_season[OWN].items()}

    # ── positions ──────────────────────────────────────────────────────
    @property
    def names(self) -> List[str]:
        return list(self.eps)

    def has(self, name: str) -> bool:
        return name in self.eps

    def label(self, name: str) -> str:
        return self.labels.get(name, name)

    def position_in(self, name: str, season: int, episode: int) -> Optional[Position]:
        """The own S/E's position in numbering `name`; None if it has none."""
        return self.from_own.get(name, {}).get((season, episode))

    def own_of(self, name: str, season: int, episode: int) -> Optional[Position]:
        """The own S/E of `name`'s (season, episode); None if unknown."""
        return self.to_own.get(name, {}).get((season, episode))

    def exists(self, name: str, season: int, episode: int) -> bool:
        return (season, episode) in self.eps.get(name, {})

    def positions_in(self, name: str, seasons: Iterable[int], episodes: Iterable[int] = ()) -> Set[Position]:
        """`name`'s positions a release name covers (its seasons' listed
        episodes, or whole seasons) that map to an own episode."""
        episodes = list(episodes or [])
        mapped = self.to_own.get(name, {})
        index = self.by_season.get(name, {})
        out: Set[Position] = set()
        for s in seasons or []:
            for e in (episodes or index.get(s, [])):
                if (s, e) in mapped:
                    out.add((s, e))
        return out

    def own_seasons_held(self, name: str, positions: Iterable[Position]) -> List[int]:
        """Own seasons all of whose episodes are among `name`'s positions."""
        held: Dict[int, int] = {}
        mapped = self.to_own.get(name, {})
        for pos in set(positions):
            target = mapped.get(pos)
            if target:
                held[target[0]] = held.get(target[0], 0) + 1
        return sorted(s for s, n in held.items() if n >= self.own_counts.get(s, 0) > 0)

    def episode_titles(self, season: int, episode: int) -> List[str]:
        """The own S/E's title in every numbering's metadata."""
        titles: List[str] = []
        for name in self.eps:
            pos = (season, episode) if name == OWN else self.position_in(name, season, episode)
            title = (self.eps[name].get(pos) or {}).get('title') if pos else None
            if title and title not in titles:
                titles.append(title)
        return titles

    # ── compatibility with the aired-only mapping ──────────────────────
    def aired_of(self, season: int, episode: int) -> Optional[Position]:
        return self.position_in(AIRED, season, episode)

    def order_of(self, season: int, episode: int) -> Optional[Position]:
        return self.own_of(AIRED, season, episode)

    def aired_positions(self, seasons: Iterable[int], episodes: Iterable[int] = ()) -> Set[Position]:
        return self.positions_in(AIRED, seasons, episodes)

    def order_seasons_held(self, aired_positions: Iterable[Position]) -> List[int]:
        return self.own_seasons_held(AIRED, aired_positions)

    @property
    def order_counts(self) -> Dict[int, int]:
        return self.own_counts

    # ── searching ──────────────────────────────────────────────────────
    def search_positions(self, season: int, episode: int, preferred: Iterable[str] = ()) -> List[Tuple[str, Position]]:
        """Distinct numbers to search the own S/E by, most used first: aired,
        own, XEM, then numberings this show's release groups were seen using.
        At most MAX_SEARCHES."""
        out: List[Tuple[str, Position]] = []
        seen: Set[Position] = set()
        for name in (AIRED, OWN, XEM, *preferred):
            if not self.has(name):
                continue
            pos = (season, episode) if name == OWN else self.position_in(name, season, episode)
            if pos and pos not in seen:
                seen.add(pos)
                out.append((name, pos))
            if len(out) >= MAX_SEARCHES:
                break
        return out


# ── release groups ─────────────────────────────────────────────────────────

_GROUP_TAIL_RE = re.compile(r'-([A-Za-z0-9][A-Za-z0-9_]{1,24})(?:\.[A-Za-z0-9]{2,4})?\s*$')
_GROUP_HEAD_RE = re.compile(r'^\s*\[([^\]]{2,40})\]')


def release_group(title: str, parsed_info: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """The release group, lower-cased: PTT's, else "[Group] ..." or "...-GROUP"."""
    group = (parsed_info or {}).get('group')
    if not group:
        m = _GROUP_HEAD_RE.match(title or '') or _GROUP_TAIL_RE.search(title or '')
        group = m.group(1) if m else None
    group = (group or '').strip().lower()
    return group or None


def release_positions(parsed_info: Optional[Dict[str, Any]]) -> Tuple[List[int], List[int]]:
    """(seasons, episodes) a parsed release names."""
    info = parsed_info or {}
    se = info.get('season_episode_info') or {}
    seasons = se.get('seasons') or info.get('seasons') or []
    episodes = se.get('episodes') or info.get('episodes') or []
    return ([s for s in seasons if isinstance(s, int) and s > 0],
            [e for e in episodes if isinstance(e, int) and e > 0])


class ReleaseNumberingStore:
    """Per (show, release group): how many releases were seen, and how many
    of them each numbering lacks. Kept in db_content/release_numbering.json."""

    def __init__(self, path: Optional[str] = None):
        self._path = path
        self._lock = threading.Lock()
        self._data: Optional[Dict[str, Any]] = None
        self._dirty = False
        self._last_save = 0.0

    @property
    def path(self) -> str:
        if self._path:
            return self._path
        base = os.environ.get('USER_DB_CONTENT', '/user/db_content')
        return os.path.join(base, 'release_numbering.json')

    def _load(self) -> Dict[str, Any]:
        if self._data is None:
            try:
                with open(self.path) as f:
                    data = json.load(f)
                self._data = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                self._data = {}
        return self._data

    def groups(self, imdb_id: str) -> Dict[str, Any]:
        with self._lock:
            return dict(self._load().get(imdb_id, {}).get('groups', {}))

    def observe(self, imdb_id: str, group: str, missing_from: Iterable[str]) -> None:
        with self._lock:
            show = self._load().setdefault(imdb_id, {})
            entry = show.setdefault('groups', {}).setdefault(group, {'seen': 0, 'missing': {}})
            entry['seen'] += 1
            for name in missing_from:
                entry['missing'][name] = entry['missing'].get(name, 0) + 1
            entry['updated'] = int(time.time())
            self._dirty = True

    def bridge(self, imdb_id: str) -> Dict[str, str]:
        with self._lock:
            return dict(self._load().get(imdb_id, {}).get('bridge', {}))

    def set_bridge(self, imdb_id: str, bridge: Dict[str, str]) -> None:
        with self._lock:
            self._load().setdefault(imdb_id, {})['bridge'] = dict(bridge)
            self._dirty = True
        self.save(force=True)

    def save(self, force: bool = False) -> None:
        with self._lock:
            if not self._dirty or (not force and time.time() - self._last_save < 30):
                return
            data = json.dumps(self._data or {})
            self._dirty = False
            self._last_save = time.time()
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = f"{self.path}.tmp"
            with open(tmp, 'w') as f:
                f.write(data)
            os.replace(tmp, self.path)
        except OSError as e:
            logging.warning(f"Could not save release numbering profiles: {e}")


release_numbering_store = ReleaseNumberingStore()


def group_numberings(cat: Catalogue, entry: Optional[Dict[str, Any]]) -> Optional[Set[str]]:
    """Numberings a group's releases fit, or None while nothing rules any out.
    A numbering lacking a fifth or more of the group's releases is ruled out
    (one stray misparse among many doesn't count)."""
    if not entry or not entry.get('seen'):
        return None
    seen = entry['seen']
    missing = entry.get('missing') or {}
    ruled_out = {name for name, n in missing.items() if n * 5 > seen}
    if not ruled_out:
        return None
    return {name for name in cat.names if name not in ruled_out}


def learn_from_releases(cat: Catalogue, imdb_id: str, results: Iterable[Dict[str, Any]],
                        store: Optional[ReleaseNumberingStore] = None) -> int:
    """Record, for each release naming explicit episodes, which numberings
    lack them. Releases no numbering has (misparses) teach nothing."""
    store = store or release_numbering_store
    seen_titles: Set[str] = set()
    count = 0
    for r in results or []:
        title = r.get('original_title') or r.get('title') or ''
        if not title or title in seen_titles:
            continue
        seen_titles.add(title)
        info = r.get('parsed_info') or {}
        if info.get('explicit_absolute') or r.get('movie_episode'):
            continue
        seasons, episodes = release_positions(info)
        if len(seasons) != 1 or not episodes:
            continue
        group = release_group(title, info)
        if not group:
            continue
        s = seasons[0]
        missing = [name for name in cat.names if not all(cat.exists(name, s, e) for e in episodes)]
        if len(missing) == len(cat.names):
            continue
        store.observe(imdb_id, group, missing)
        count += 1
    if count:
        store.save()
    return count


def candidate_numberings(cat: Catalogue, allowed: Optional[Set[str]], fits) -> List[str]:
    """The numberings to read a release through: those its group may use that
    have its numbers, common ones first; the rest only if no common one fits."""
    pool = [n for n in cat.names if (allowed is None or n in allowed) and fits(n)]
    common = [n for n in COMMON if n in pool]
    if common:
        return common
    return pool


def resolve_release(cat: Catalogue, imdb_id: Optional[str], result: Dict[str, Any], season: int, episode: int,
                    store: Optional[ReleaseNumberingStore] = None) -> Tuple[Optional[str], str]:
    """Which numbering names this release as the own S/E (season, episode).

    Returns (numbering, why). numbering is None when the release is another
    episode, or could be this one or another and doesn't name this one's
    title. Releases named only by absolute number pass as 'own' (absolute
    numbers are the show's own).
    """
    store = store or release_numbering_store
    info = result.get('parsed_info') or {}
    if result.get('movie_episode'):
        return OWN, 'movie standing in for the episode'
    seasons, episodes = release_positions(info)
    if not seasons:
        return OWN, 'named by absolute number'
    target = (season, episode)
    title = result.get('original_title') or result.get('title') or ''
    group = release_group(title, info)
    allowed = group_numberings(cat, store.groups(imdb_id).get(group)) if (imdb_id and group) else None

    def covers(name: str) -> Optional[bool]:
        """Whether the release holds the target in this numbering; None when it doesn't fit it."""
        if episodes:
            if len(seasons) != 1 or not all(cat.exists(name, seasons[0], e) for e in episodes):
                return None
            return any(cat.own_of(name, seasons[0], e) == target for e in episodes)
        if not any(s in cat.by_season.get(name, {}) for s in seasons):
            return None
        pos = cat.position_in(name, season, episode) if name != OWN else target
        return bool(pos and pos[0] in seasons)

    names = candidate_numberings(cat, allowed, lambda n: covers(n) is not None)
    if not names:
        return None, ("its numbers are in none of the show's numberings"
                      + (f" its group '{group}' uses" if allowed is not None else ''))
    verdicts = {n: covers(n) for n in names}
    yes = [n for n in names if verdicts[n]]
    if not yes:
        return None, f"another episode in {', '.join(cat.label(n) for n in names)}"
    if len(yes) == len(names):
        return yes[0], f"this episode in {', '.join(cat.label(n) for n in names)}"
    if title_confirms(title, cat.episode_titles(season, episode)):
        return yes[0], 'the title names the episode'
    no = [n for n in names if n not in yes]
    return None, (f"this episode in {', '.join(cat.label(n) for n in yes)} but another in "
                  f"{', '.join(cat.label(n) for n in no)}"
                  + (f", and group '{group}' hasn't shown which it uses" if group else '')
                  + ", and the title doesn't name it")


def release_numbering_for_files(cat: Catalogue, imdb_id: Optional[str], parsed_files: Iterable[Dict[str, Any]],
                                torrent_title: Optional[str] = None,
                                store: Optional[ReleaseNumberingStore] = None) -> Optional[str]:
    """The numbering a pack's files use: the common numbering (own, aired,
    XEM) or else any, that has every file's S/E and its group may use. When
    the files fit several, the first common one; None when none fits."""
    store = store or release_numbering_store
    positions: Set[Position] = set()
    groups: Dict[str, int] = {}
    for pf in parsed_files or []:
        info = pf.get('parsed_info') or {}
        if info.get('is_anime_special_content') or info.get('explicit_absolute'):
            continue
        seasons, episodes = release_positions(info)
        if len(seasons) == 1 and episodes:
            positions.update((seasons[0], e) for e in episodes)
        g = release_group(os.path.basename(pf.get('path') or ''), info)
        if g:
            groups[g] = groups.get(g, 0) + 1
    if not positions:
        return None
    group = max(groups, key=groups.get) if groups else release_group(torrent_title or '')
    allowed = group_numberings(cat, store.groups(imdb_id).get(group)) if (imdb_id and group) else None
    names = candidate_numberings(cat, allowed, lambda n: all(cat.exists(n, s, e) for s, e in positions))
    return names[0] if names else None


# ── building ───────────────────────────────────────────────────────────────

_ORDER_TTL = 60          # how long a show's chosen order is trusted before it is read again
_MAPPING_TTL = 6 * 3600
_FAILED_TTL = 300
_cache: Dict[str, Tuple[float, Optional[str], float, Optional[Catalogue]]] = {}
_cache_lock = threading.Lock()
_build_locks: Dict[str, threading.Lock] = {}
MAX_BRIDGE_LOOKUPS = 400


def _xem_seasons(xem_mapping: Any, aired_seasons: Dict[Any, Any]) -> Optional[Dict[int, Dict[str, Any]]]:
    """XEM's scene numbers as a seasons dict of the aired episodes they name;
    None when XEM numbers every episode as aired does."""
    if not isinstance(xem_mapping, list):
        return None
    aired = _regular_episodes(aired_seasons)
    seasons: Dict[int, Dict[str, Any]] = {}
    differs = False
    for entry in xem_mapping:
        scene, tvdb = (entry or {}).get('scene') or {}, (entry or {}).get('tvdb') or {}
        try:
            scene_pos = (int(scene['season']), int(scene['episode']))
            tvdb_pos = (int(tvdb['season']), int(tvdb['episode']))
        except (KeyError, TypeError, ValueError):
            continue
        ep = aired.get(tvdb_pos)
        if ep is None:
            continue
        differs = differs or scene_pos != tvdb_pos
        seasons.setdefault(scene_pos[0], {'episodes': {}})['episodes'][scene_pos[1]] = ep
    return seasons if differs else None


def _show_ids(imdb_id: str) -> Tuple[Optional[str], Any]:
    """(TMDB show ID, XEM mapping) from the stored show metadata."""
    try:
        from cli_battery.app.direct_api import DirectAPI
        metadata, _ = DirectAPI.get_show_metadata(imdb_id)
    except Exception as e:
        logging.debug(f"Show metadata for {imdb_id} unavailable: {e}")
        return None, None
    metadata = metadata or {}
    ids = metadata.get('ids') or {}
    return (str(ids.get('tmdb')) if isinstance(ids, dict) and ids.get('tmdb') else None,
            metadata.get('xem_mapping'))


def _tmdb_bridge(imdb_id: str, tmdb_show_id: Optional[str], tmdb_groups: Dict[str, Dict[Any, Any]],
                 store: ReleaseNumberingStore) -> Dict[str, str]:
    """TMDB episode ID -> TVDB episode ID for the groups' episodes, from
    TMDB's external IDs (one request per episode, once: IDs don't change)."""
    bridge = store.bridge(imdb_id)
    if not tmdb_show_id or not tmdb_groups:
        return bridge
    wanted: Dict[str, Tuple[int, int]] = {}
    for seasons in tmdb_groups.values():
        for ep in _regular_episodes(seasons).values():
            tmdb_ep = ep.get('tmdb_id')
            if (tmdb_ep and str(tmdb_ep) not in bridge and ep.get('source_season') is not None
                    and ep.get('source_episode') is not None):
                wanted.setdefault(str(tmdb_ep), (ep['source_season'], ep['source_episode']))
    if not wanted:
        return bridge
    from concurrent.futures import ThreadPoolExecutor
    from cli_battery.app.tmdb_episode_groups import _get as tmdb_get
    items = list(wanted.items())[:MAX_BRIDGE_LOOKUPS]

    def lookup(item):
        tmdb_ep, (s, e) = item
        data = tmdb_get(f"/tv/{tmdb_show_id}/season/{s}/episode/{e}/external_ids") or {}
        return tmdb_ep, data.get('tvdb_id')

    added = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        for tmdb_ep, tvdb_ep in pool.map(lookup, items):
            if tvdb_ep:
                bridge[tmdb_ep] = str(tvdb_ep)
                added += 1
    if added:
        store.set_bridge(imdb_id, bridge)
        logging.info(f"Episode numberings for {imdb_id}: bridged {added} TMDB episodes to TVDB")
    return bridge


def build_catalogue(imdb_id: str, order: str, store: Optional[ReleaseNumberingStore] = None) -> Optional[Catalogue]:
    """Fetch every numbering of a show set to `order`. None when the own or
    the aired list can't be fetched."""
    store = store or release_numbering_store
    from cli_battery.app import tvdb_client
    from cli_battery.app.episode_order import fetch_seasons_for_order
    own = fetch_seasons_for_order(imdb_id, order)
    aired = fetch_seasons_for_order(imdb_id, 'default')
    if not own or not aired:
        return None
    tmdb_show_id, xem_mapping = _show_ids(imdb_id)
    numberings: Dict[str, Optional[Dict[Any, Any]]] = {AIRED: aired}
    labels = {OWN: f"the show's order ({order})", AIRED: 'TVDB aired', XEM: 'XEM scene'}
    xem = _xem_seasons(xem_mapping, aired)
    if xem:
        numberings[XEM] = xem
    if tvdb_client.is_available():
        try:
            for st in tvdb_client.get_season_types(imdb_id) or []:
                name = f"tvdb:{st['type']}"
                if st['type'] in ('official', 'default') or name == order:
                    continue
                seasons = tvdb_client.get_seasons_for_season_type(imdb_id, st['type'])
                if seasons:
                    numberings[name] = seasons
                    labels[name] = f"TVDB {st.get('name') or st['type']}"
        except Exception as e:
            logging.warning(f"Could not fetch TVDB orders for {imdb_id}: {e}")
    tmdb_groups: Dict[str, Dict[Any, Any]] = {}
    if order.startswith('tmdb_group:'):
        tmdb_groups[OWN] = own
    if tmdb_show_id:
        try:
            from cli_battery.app.tmdb_episode_groups import get_seasons_for_episode_group, list_episode_groups
            for group in list_episode_groups(tmdb_show_id):
                name = f"tmdb_group:{group['id']}"
                if not group.get('episode_count') or name == order:
                    continue
                seasons = get_seasons_for_episode_group(group['id'])
                if seasons:
                    numberings[name] = seasons
                    tmdb_groups[name] = seasons
                    labels[name] = f"TMDB '{group.get('name')}'"
        except Exception as e:
            logging.warning(f"Could not fetch TMDB episode groups for {imdb_id}: {e}")
    bridge = _tmdb_bridge(imdb_id, tmdb_show_id, tmdb_groups, store)
    cat = Catalogue(own, numberings, bridge=bridge, own_is_tvdb=not order.startswith('tmdb_group:'),
                    labels=labels)
    joined = {n: len(cat.to_own.get(n, {})) for n in cat.names if n != OWN}
    logging.info(f"Episode numberings for {imdb_id} (order {order}): "
                 + ', '.join(f"{cat.label(n)} {k}/{len(cat.eps.get(n, {}))}" for n, k in joined.items()))
    return cat


def order_mapping(imdb_id: Optional[str]) -> Optional[Catalogue]:
    """The catalogue of a show set to a non-default episode order; None for
    the default order, or when its numberings can't be fetched."""
    if not imdb_id:
        return None
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(imdb_id)
    if hit and now - hit[0] < _ORDER_TTL:
        return hit[3]

    from cli_battery.app.episode_order import show_episode_order
    order = show_episode_order(imdb_id)
    if not order:
        with _cache_lock:
            _cache[imdb_id] = (now, None, now, None)
        return None
    if hit and hit[1] == order and hit[3] is not None and now - hit[2] < _MAPPING_TTL:
        with _cache_lock:
            _cache[imdb_id] = (now, order, hit[2], hit[3])
        return hit[3]
    if hit and hit[1] == order and hit[3] is None and now - hit[2] < _FAILED_TTL:
        return None

    with _cache_lock:
        build_lock = _build_locks.setdefault(imdb_id, threading.Lock())
    with build_lock:
        with _cache_lock:
            again = _cache.get(imdb_id)
        if again and again is not hit and again[1] == order and time.monotonic() - again[2] < _MAPPING_TTL:
            return again[3]
        catalogue = None
        try:
            catalogue = build_catalogue(imdb_id, order)
        except Exception as e:
            logging.error(f"Could not build episode numberings for {imdb_id} ({order}): {e}", exc_info=True)
        built = time.monotonic()
        with _cache_lock:
            if len(_cache) > 500:
                _cache.clear()
            _cache[imdb_id] = (built, order, built, catalogue)
    return catalogue


def clear_order_mapping_cache(imdb_id: Optional[str] = None) -> None:
    with _cache_lock:
        if imdb_id is None:
            _cache.clear()
        else:
            _cache.pop(imdb_id, None)


# Old name, for callers and tests that build one from two lists
def OrderMapping(order_seasons, aired_seasons) -> Catalogue:  # noqa: N802
    return Catalogue(order_seasons, {AIRED: aired_seasons})
