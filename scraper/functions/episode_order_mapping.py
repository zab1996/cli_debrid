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
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

Position = Tuple[int, int]

OWN = 'own'
AIRED = 'aired'
XEM = 'xem'
TITLE = 'title'  # no numbering puts the release on the episode; its title does
# The numberings a release is read through when its group says nothing else
COMMON = (OWN, AIRED, XEM)
MAX_SEARCHES = 3
MIN_SEEN_FOR_FIT = 3
FAN_GROUP_TYPES = (5, 6)  # TMDB episode group types: story arc, production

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
    """Lower-cased words, accents dropped ("Pokémon" = "pokemon") and
    apostrophes joined ("Ditto's" = "dittos"), as release names write them."""
    text = unicodedata.normalize('NFKD', text or '')
    text = ''.join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"['\u2019`]", '', text.lower())
    return [w for w in re.split(r'[^a-z0-9]+', text) if w]


def titles_match(a: Optional[str], b: Optional[str]) -> bool:
    """Two episode titles of the same episode, as differently written lists
    have them ("Snow Way Out" / "Snow Way Out!", "Wake Up Snorlax!" / "Wake
    Up, Snorlax!"): equal words, or one's words starting the other's."""
    wa, wb = _title_words(a), _title_words(b)
    if not wa or not wb:
        return False
    short, long_ = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    return long_[:len(short)] == short and len(short) >= max(1, len(long_) // 2)


def title_confirms(release_title: str, episode_titles: Iterable[str]) -> bool:
    """True when the release names one of the episode's titles: every word of
    the title, in order, among the release's words. One-word titles and short
    two-word ones ("Rebirth", "The End", "Episode 5") are too common to
    confirm anything; "Why Wynaut" or "Hoenn Alone" are not."""
    words = _title_words(release_title)
    for ep_title in episode_titles:
        want = _title_words(ep_title)
        if len(want) < 2 or want[:1] in (['episode'], ['part'], ['chapter']):
            continue
        if len(want) == 2 and len(''.join(want)) < 10:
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
                 labels: Optional[Dict[str, str]] = None, fan_orders: Iterable[str] = ()):
        self.fan_orders: Set[str] = set(fan_orders)
        self.show_titles: List[str] = []  # the show's title and aliases, for telling its releases apart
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

        by_title: Dict[str, List[Position]] = {}
        for pos, ep in self.eps[OWN].items():
            key = ' '.join(_title_words(ep.get('title')))
            if key:
                by_title.setdefault(key, []).append(pos)
        self.join_fixes: Dict[str, int] = {}

        for name, seasons in numberings.items():
            if name == OWN or not seasons:
                continue
            eps = _regular_episodes(seasons)
            mapped: Dict[Position, Position] = {}
            bridged = not _is_tvdb_numbering(name) or not own_is_tvdb
            fixes = 0
            for pos, ep in eps.items():
                target = next((by_key[k] for k in sorted(keys(ep)) if k in by_key), None)
                if target is None and _is_tvdb_numbering(name):
                    n = _absolute(ep)
                    if n and len(by_abs.get(n, [])) == 1:
                        target = by_abs[n][0]
                if bridged and ep.get('title'):
                    # TMDB's TVDB IDs are sometimes another episode's (Pokémon's "Original
                    # US Home Media Order" S01E38, "Snow Way Out!", carries the ID of
                    # "Make Room for Gloom"). Titles are often translated differently, so
                    # only a title that is exactly another episode's moves the join.
                    own_title = (self.eps[OWN].get(target) or {}).get('title') if target else None
                    if target is None or (own_title and not titles_match(own_title, ep['title'])):
                        same = by_title.get(' '.join(_title_words(ep['title'])), [])
                        if len(same) == 1 and same[0] != target:
                            target = same[0]
                            fixes += 1
                if target is not None:
                    mapped[pos] = target
            if fixes:
                self.join_fixes[name] = fixes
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
            if name != OWN and not _is_tvdb_numbering(name):
                continue
            pos = (season, episode) if name == OWN else self.position_in(name, season, episode)
            title = (self.eps[name].get(pos) or {}).get('title') if pos else None
            if title and title not in titles:
                titles.append(title)
        return titles

    def season_ends(self, season: int) -> List[int]:
        """The distinct last episodes of `season` across the numberings
        releases may use, shortest first: Kai's season 6 [18, 23, ...]."""
        ends = set()
        for name, index in self.by_season.items():
            if name in self.fan_orders:
                continue
            episodes = index.get(season)
            if episodes:
                ends.add(episodes[-1])
        return sorted(ends)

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
_SE_TOKEN_RE = re.compile(r'(?i)(?:^|[^a-z0-9])s\d{1,4}(?:e\d{1,4})?(?:[^a-z0-9]|$)')
_NOISE_TOKENS = re.compile(r'^(?:\d{3,4}p|mkv|mp4|avi|ts|nzb|torrent|x26[45]|h26[45]|hevc|avc|10bit|8bit)$')


def release_group(title: str, parsed_info: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """The release group, lower-cased: PTT's, else "[Group] ..." or "...-GROUP"."""
    group = (parsed_info or {}).get('group')
    if not group:
        m = _GROUP_HEAD_RE.match(title or '') or _GROUP_TAIL_RE.search(title or '')
        group = m.group(1) if m else None
    group = (group or '').strip().lower()
    return group or None


def release_family(title: str, parsed_info: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Which releases number alike: the release group, or for a release
    without one, how it is written: "Dragon.Ball.Kai.S02E02.BDRip.Dual.Audio.1080p"
    is "~dragon ball kai|bdrip dual audio" (the US releases say "Z Kai")."""
    group = release_group(title, parsed_info)
    if group:
        return group
    m = _SE_TOKEN_RE.search(title or '')
    if not m:
        return None
    before = ' '.join(_title_words(title[:m.start()]))
    after = ' '.join(w for w in _title_words(title[m.end():]) if not _NOISE_TOKENS.match(w))
    return f"~{before}|{after}" if before else None


def release_positions(parsed_info: Optional[Dict[str, Any]]) -> Tuple[List[int], List[int]]:
    """(seasons, episodes) a parsed release names."""
    info = parsed_info or {}
    se = info.get('season_episode_info') or {}
    if 'seasons' in info and not info.get('seasons') and info.get('episodes'):
        # "[Anime Time] Pokemon - 955": named by absolute number (the season
        # detection's default season 1 isn't the release's)
        return [], [e for e in info['episodes'] if isinstance(e, int) and e > 0]
    seasons = se.get('seasons') or info.get('seasons') or []
    episodes = se.get('episodes') or info.get('episodes') or []
    return ([s for s in seasons if isinstance(s, int) and s > 0],
            [e for e in episodes if isinstance(e, int) and e > 0])


PROBE_TTL = 7 * 86400


class ReleaseNumberingStore:
    """Per (show, release group): releases seen, how many each numbering
    lacks, and the highest episode seen per season; plus which season numbers
    were searched to learn them, and the TMDB->TVDB episode bridge.
    Kept in db_content/release_numbering.json."""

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

    def observe(self, imdb_id: str, group: str, missing_from: Iterable[str],
                season: Optional[int] = None, max_episode: Optional[int] = None) -> None:
        with self._lock:
            show = self._load().setdefault(imdb_id, {})
            entry = show.setdefault('groups', {}).setdefault(group, {'seen': 0, 'missing': {}})
            entry['seen'] += 1
            for name in missing_from:
                entry['missing'][name] = entry['missing'].get(name, 0) + 1
            if season:
                # Groups can switch numbering mid-show (TABULARiA: DVD numbers up
                # to season 5, the US Blu-ray's from season 6), so each season
                # keeps its own count too.
                per = entry.setdefault('seasons', {}).setdefault(str(season), {'seen': 0, 'missing': {}})
                per['seen'] += 1
                for name in missing_from:
                    per['missing'][name] = per['missing'].get(name, 0) + 1
            if season and max_episode:
                maxes = entry.setdefault('max_episode', {})
                key = str(season)
                maxes[key] = max(maxes.get(key, 0), max_episode)
            entry['updated'] = int(time.time())
            self._dirty = True

    @staticmethod
    def _probe_key(season: int, episode: Optional[int]) -> str:
        return f"{season}:{episode}" if episode else str(season)

    def probe_due(self, imdb_id: str, season: int, episode: Optional[int] = None) -> bool:
        """Whether S/E hasn't been searched to learn numberings this week.
        Tracked per episode: which season ends are worth searching depends on
        the releases at hand, so another episode's scrape may need another end."""
        with self._lock:
            at = self._load().get(imdb_id, {}).get('probed', {}).get(self._probe_key(season, episode))
        return not at or time.time() - at > PROBE_TTL

    def mark_probed(self, imdb_id: str, season: int, episode: Optional[int] = None) -> None:
        with self._lock:
            self._load().setdefault(imdb_id, {}).setdefault('probed', {})[self._probe_key(season, episode)] = int(time.time())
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


def _ruled_out(counts: Optional[Dict[str, Any]]) -> Set[str]:
    """Numberings lacking more than a fifth of these releases (one stray
    misparse among many doesn't count)."""
    if not counts or not counts.get('seen'):
        return set()
    seen = counts['seen']
    return {name for name, n in (counts.get('missing') or {}).items() if n * 5 > seen}


def group_numberings(cat: Catalogue, entry: Optional[Dict[str, Any]],
                     season: Optional[int] = None) -> Optional[Set[str]]:
    """Numberings a group's releases fit, or None while nothing rules any out.
    Counted over all its releases and, given a season, over that season's:
    TABULARiA's season 6 has an E23, so it isn't the DVD's (18 episodes)
    there, though most of its releases fit the DVD."""
    if not entry:
        return None
    ruled_out = _ruled_out(entry)
    if season is not None:
        ruled_out |= _ruled_out((entry.get('seasons') or {}).get(str(season)))
    if not ruled_out:
        return None
    return {name for name in cat.names if name not in ruled_out}


def exact_fits(cat: Catalogue, entry: Optional[Dict[str, Any]], name: str) -> int:
    """Seasons whose highest episode the group was seen with is exactly the
    numbering's last episode of that season: TABULARiA's S06 ends at E23,
    which is the US Blu-ray's season 6, not the DVD's (18) or a fan order's."""
    maxes = (entry or {}).get('max_episode') or {}
    if (entry or {}).get('seen', 0) < MIN_SEEN_FOR_FIT:
        return 0  # one or two releases don't show where a season ends
    fits = 0
    for season, top in maxes.items():
        episodes = cat.by_season.get(name, {}).get(int(season))
        if top > 1 and episodes and episodes[-1] == top:
            fits += 1
    return fits


def learn_from_releases(cat: Catalogue, imdb_id: str, results: Iterable[Dict[str, Any]],
                        store: Optional[ReleaseNumberingStore] = None) -> int:
    """Record, for each release naming explicit episodes, which numberings
    lack them and its highest episode. Releases no numbering has (misparses)
    teach nothing."""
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
        if not is_show_release(cat, title, info):
            continue  # "Dragon Ball Super" turns up in a Dragon Ball Kai search
        family = release_family(title, info)
        if not family:
            continue
        s = seasons[0]
        missing = [name for name in cat.names if not all(cat.exists(name, s, e) for e in episodes)]
        if len(missing) == len(cat.names):
            continue
        store.observe(imdb_id, family, missing, s, max(episodes))
        count += 1
    if count:
        store.save()
    return count


def is_show_release(cat: Catalogue, title: str, parsed_info: Optional[Dict[str, Any]] = None) -> bool:
    """Whether a release names this show (its title or an alias, extra words
    allowed: "Dragon Ball Z Kai" for "Dragon Ball Kai"), not another one the
    search also found ("Dragon Ball Super"). True when the show's titles are
    unknown."""
    if not cat.show_titles:
        return True
    named = (parsed_info or {}).get('title')
    if not named:
        m = _SE_TOKEN_RE.search(title or '')
        named = title[:m.start()] if m else title
    words = _title_words(named)
    words = [w for w in words if not re.fullmatch(r'(19|20)\d\d', w)]
    if not words:
        return False
    for show in cat.show_titles:
        want = [w for w in _title_words(show) if not re.fullmatch(r'(19|20)\d\d', w)]
        if not want:
            continue
        extra = [w for w in words if w not in want]
        if all(w in words for w in want) and len(extra) <= 1:
            return True
    return False


def candidate_numberings(cat: Catalogue, allowed: Optional[Set[str]], fits) -> List[str]:
    """The numberings to read a release through: those its group may use that
    have its numbers, common ones first; the rest (not fan orders) only if no
    common one fits."""
    pool = [n for n in cat.names if (allowed is None or n in allowed) and fits(n)]
    common = [n for n in COMMON if n in pool]
    if common:
        return common
    return [n for n in pool if n not in cat.fan_orders]


def _settle(cat: Catalogue, entry: Optional[Dict[str, Any]], names: List[str], verdict) -> Optional[str]:
    """When the numberings disagree: the one fitting the group's seasons
    exactly, if exactly one fits best."""
    if not entry:
        return None
    scores = {n: exact_fits(cat, entry, n) for n in names}
    best = max(scores.values())
    if best < 1:
        return None
    top = [n for n in names if scores[n] == best]
    if len({bool(verdict(n)) for n in top}) == 1:
        return top[0]
    return None


def resolve_release(cat: Catalogue, imdb_id: Optional[str], result: Dict[str, Any], season: int, episode: int,
                    store: Optional[ReleaseNumberingStore] = None) -> Tuple[Optional[str], str]:
    """Which numbering names this release as the own S/E (season, episode).

    Returns (numbering, why). numbering is None when the release is another
    episode, or could be this one or another and neither its group's
    seasons nor its title settle it. Releases named only by absolute number
    pass as 'own' (absolute numbers are the show's own).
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
    family = release_family(title, info)
    entry = store.groups(imdb_id).get(family) if (imdb_id and family) else None
    allowed = group_numberings(cat, entry, seasons[0] if len(seasons) == 1 else None)
    who = f"'{family}'" if family else 'its group'

    def covers(name: str) -> Optional[bool]:
        """Whether the release holds the target in this numbering; None when it doesn't fit it."""
        if episodes:
            if len(seasons) != 1:
                return None
            owns = [cat.own_of(name, seasons[0], e) for e in episodes]
            if any(o is None for o in owns):
                return None  # numbers it lacks, or episodes not joined to the show's: no say
            return target in owns
        if not any(s in cat.by_season.get(name, {}) for s in seasons):
            return None
        pos = cat.position_in(name, season, episode) if name != OWN else target
        return bool(pos and pos[0] in seasons)

    # A release that names this episode's title is this episode, whatever
    # numbering it uses (SRS: "Pokemon.S01E35.The.Bridge.Bike.Gang" is DVD S01E36),
    # unless its numbers point at another episode it names too.
    target_titles = cat.episode_titles(season, episode)
    if title_confirms(title, target_titles):
        fitting = [n for n in cat.names if n not in cat.fan_orders and covers(n) is not None]
        others: Set[Position] = set()
        for n in fitting:
            for e in (episodes or []):
                own = cat.own_of(n, seasons[0], e) if len(seasons) == 1 else None
                if own and own != target:
                    others.add(own)
        if not any(title_confirms(title, [t for t in cat.episode_titles(*o) if t not in target_titles])
                   for o in others):
            via = next((n for n in fitting if covers(n)), None)
            return via or TITLE, 'the title names the episode'

    names = candidate_numberings(cat, allowed, lambda n: covers(n) is not None)
    if not names:
        return None, ("its numbers are in none of the show's numberings"
                      + (f" {who} uses" if allowed is not None else ''))
    verdicts = {n: covers(n) for n in names}
    yes = [n for n in names if verdicts[n]]
    if len(yes) == len(names):
        return yes[0], f"this episode in {', '.join(cat.label(n) for n in names)}"
    settled = _settle(cat, entry, names, verdicts.get) if len(names) > 1 else None
    if settled:
        if verdicts[settled]:
            return settled, f"this episode in {cat.label(settled)}, whose seasons {who}'s releases fit"
        return None, f"another episode in {cat.label(settled)}, whose seasons {who}'s releases fit"
    if not yes:
        return None, f"another episode in {', '.join(cat.label(n) for n in names)}"
    no = [n for n in names if n not in yes]
    return None, (f"this episode in {', '.join(cat.label(n) for n in yes)} but another in "
                  f"{', '.join(cat.label(n) for n in no)}; {who} hasn't shown which it uses"
                  ", and the title doesn't name the episode")


MAX_PROBES_PER_SEASON = 3


def probe_episodes(cat: Catalogue, imdb_id: Optional[str], releases: Iterable[Dict[str, Any]], season: int,
                   store: Optional[ReleaseNumberingStore] = None) -> List[int]:
    """Episodes of `season` worth searching to learn which numbering these
    releases' groups use: the last episodes of the season in the numberings
    those releases could be in (their numbers fit, their group isn't known
    not to use it), past the shortest. Kai's season 6 is E18 on DVD and E23
    on the US Blu-ray, so a TABULARiA "S06E03" asks for S06E23."""
    store = store or release_numbering_store
    groups = store.groups(imdb_id) if imdb_id else {}
    names: Set[str] = set()
    for r in releases or []:
        info = r.get('parsed_info') or {}
        seasons, episodes = release_positions(info)
        if seasons != [season]:
            continue
        family = release_family(r.get('original_title') or r.get('title') or '', info)
        allowed = group_numberings(cat, groups.get(family), season) if family else None
        for n in cat.names:
            if n in cat.fan_orders or (allowed is not None and n not in allowed):
                continue
            if all(cat.exists(n, season, e) for e in (episodes or [1])):
                names.add(n)
    end_of = {n: cat.by_season[n][season][-1] for n in names if cat.by_season.get(n, {}).get(season)}
    ends = sorted(set(end_of.values()))
    if len(ends) < 2:
        return []
    # First the next end past each common numbering's (that's what tells DVD
    # from Blu-ray), then the common ends themselves, then the rest
    common_ends = sorted({end_of[n] for n in COMMON if n in end_of})
    picks: List[int] = []
    for ce in common_ends:
        above = [e for e in ends if e > ce]
        if above:
            picks.append(above[0])
    picks += [e for e in common_ends if e != ends[0]]
    picks += ends[1:]
    return list(dict.fromkeys(picks))[:MAX_PROBES_PER_SEASON]


def release_numbering_for_files(cat: Catalogue, imdb_id: Optional[str], parsed_files: Iterable[Dict[str, Any]],
                                torrent_title: Optional[str] = None,
                                store: Optional[ReleaseNumberingStore] = None) -> Optional[str]:
    """The numbering a pack's files use: of the numberings that have every
    file's S/E and its group may use, the common one (own, aired, XEM), else
    the one fitting the pack's own seasons exactly; None when none fits."""
    store = store or release_numbering_store
    positions: Set[Position] = set()
    families: Dict[str, int] = {}
    for pf in parsed_files or []:
        info = pf.get('parsed_info') or {}
        if info.get('is_anime_special_content') or info.get('explicit_absolute'):
            continue
        seasons, episodes = release_positions(info)
        if len(seasons) == 1 and episodes:
            positions.update((seasons[0], e) for e in episodes)
        f = release_family(os.path.basename(pf.get('path') or ''), info)
        if f:
            families[f] = families.get(f, 0) + 1
    if not positions:
        return None
    family = max(families, key=families.get) if families else release_family(torrent_title or '')
    entry = dict(store.groups(imdb_id).get(family) or {}) if (imdb_id and family) else {}
    maxes = dict(entry.get('max_episode') or {})
    for s, e in positions:  # the pack itself shows where its seasons end
        maxes[str(s)] = max(maxes.get(str(s), 0), e)
    entry['max_episode'] = maxes
    entry['seen'] = max(entry.get('seen', 0), len(positions))
    pack_seasons = {s for s, _ in positions}
    allowed = group_numberings(cat, entry, next(iter(pack_seasons)) if len(pack_seasons) == 1 else None)
    names = candidate_numberings(cat, allowed, lambda n: all(cat.exists(n, s, e) for s, e in positions))
    if len(names) > 1 and not set(names) & set(COMMON):
        def placement(n):
            return tuple(sorted(cat.own_of(n, s, e) or (0, 0) for s, e in positions))
        scores = {n: exact_fits(cat, entry, n) for n in names}
        best = max(scores.values())
        top = [n for n in names if scores[n] == best] if best >= 1 else names
        return top[0] if len({placement(n) for n in top}) == 1 else None
    return names[0] if names else None


# ── building ───────────────────────────────────────────────────────────────

_ORDER_TTL = 60          # how long a show's chosen order is trusted before it is read again
_MAPPING_TTL = 6 * 3600
_FAILED_TTL = 300
_cache: Dict[str, Tuple[float, Optional[str], float, Optional[Catalogue]]] = {}
_cache_lock = threading.Lock()
_build_locks: Dict[str, threading.Lock] = {}
MAX_BRIDGE_LOOKUPS = 2500  # One Piece: ~1,200 episodes; once per show, then stored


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


def _show_titles(imdb_id: str, metadata: Dict[str, Any]) -> List[str]:
    titles = [metadata.get('title')] if metadata.get('title') else []
    try:
        from cli_battery.app.direct_api import DirectAPI
        aliases, _ = DirectAPI.get_show_aliases(imdb_id)
        for values in (aliases or {}).values():
            titles.extend(v for v in (values or []) if isinstance(v, str))
    except Exception as e:
        logging.debug(f"Aliases for {imdb_id} unavailable: {e}")
    return list(dict.fromkeys(t for t in titles if t))


def _show_ids(imdb_id: str) -> Tuple[Optional[str], Any, List[str]]:
    """(TMDB show ID, XEM mapping, titles and aliases) from the stored show metadata."""
    try:
        from cli_battery.app.direct_api import DirectAPI
        metadata, _ = DirectAPI.get_show_metadata(imdb_id)
        if metadata and 'xem_mapping' not in metadata:
            # A stale show is refreshed without XEM; the next read fetches it
            metadata, _ = DirectAPI.get_show_metadata(imdb_id)
    except Exception as e:
        logging.debug(f"Show metadata for {imdb_id} unavailable: {e}")
        return None, None, []
    metadata = metadata or {}
    ids = metadata.get('ids') or {}
    return (str(ids.get('tmdb')) if isinstance(ids, dict) and ids.get('tmdb') else None,
            metadata.get('xem_mapping'), _show_titles(imdb_id, metadata))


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
    tmdb_show_id, xem_mapping, show_titles = _show_ids(imdb_id)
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
    fan_orders: Set[str] = set()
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
                    # Story arcs and production orders are how fans sort a show, not how
                    # releases are numbered; TMDB's absolute lists repeat TVDB's
                    if group.get('type') in FAN_GROUP_TYPES or (
                            group.get('type') == 2 and 'tvdb:absolute' in numberings):
                        fan_orders.add(name)
        except Exception as e:
            logging.warning(f"Could not fetch TMDB episode groups for {imdb_id}: {e}")
    bridge = _tmdb_bridge(imdb_id, tmdb_show_id, tmdb_groups, store)
    cat = Catalogue(own, numberings, bridge=bridge, own_is_tvdb=not order.startswith('tmdb_group:'),
                    labels=labels, fan_orders=fan_orders)
    cat.show_titles = show_titles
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
