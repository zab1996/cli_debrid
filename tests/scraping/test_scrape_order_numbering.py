"""Shows set to another episode order: every numbering joined by episode,
release groups' numberings learnt from their releases, and each release read
through its group's numbering (scraper/functions/episode_order_mapping.py).

Dragon Ball Kai (library: TVDB DVD order), 2026-12-02: its US Blu-ray
"S02E01" (TENEIGHTY) is a Namek episode, DVD S02E01, while the Japanese
groups' "S02E01" is aired S02E01 = DVD S05E01 (Buu saga). The US Blu-ray
(TMDB group, TABULARiA) has 23-episode seasons from season 5 on, so its
"S06E03" is DVD S06E02, and only it has an "S06E23".
"""
import os
import tempfile
import unittest
from unittest import mock

import database  # noqa: F401 - app import order
from scraper import scraper as scraper_mod
from scraper.functions import episode_order_mapping as eom
from scraper.functions.episode_order_mapping import (
    AIRED, OWN, Catalogue, ReleaseNumberingStore, current_numbering_pass, learn_from_releases,
    release_numbering_for_files, resolve_release, title_confirms)

BD = 'tmdb_group:bd'
NAMEK_1 = 'The Spaceship that Leaves for Namek'
BUU_1 = 'Seven Years Later! Starting Today, Gohan is a High School Student'


def _ep(tvdb=None, tmdb=None, title=''):
    return {'tvdb_id': tvdb, 'tmdb_id': tmdb, 'title': title}


def _kai():
    dvd = {2: {'episodes': {1: _ep(201, title=NAMEK_1)}},
           5: {'episodes': {1: _ep(501, title=BUU_1), 2: _ep(502)}},
           6: {'episodes': {1: _ep(601), 2: _ep(602)}}}
    aired = {1: {'episodes': {27: _ep(201, title=NAMEK_1)}},
             2: {'episodes': {1: _ep(501, title=BUU_1), 2: _ep(502), 20: _ep(601), 21: _ep(602)}}}
    # US Blu-ray: S06 starts one episode earlier, and runs to E23
    bd = {2: {'episodes': {1: _ep(tmdb=9201)}},
          5: {'episodes': {1: _ep(tmdb=9501), 2: _ep(tmdb=9502)}},
          6: {'episodes': {1: _ep(tmdb=9600), 2: _ep(tmdb=9601), 3: _ep(tmdb=9602), 23: _ep(tmdb=9699)}}}
    bridge = {'9201': '201', '9501': '501', '9502': '502', '9601': '601', '9602': '602'}
    return Catalogue(dvd, {AIRED: aired, BD: bd}, bridge=bridge)


def _one_piece():
    # DVD S15E01 is aired S13E41, and aired has an S15E01 too (another episode).
    dvd = {15: {'episodes': {1: _ep(941, title='Arriving at the Grand Line')}},
           17: {'episodes': {5: _ep(1001, title='Something Else Entirely Here')}}}
    aired = {13: {'episodes': {41: _ep(941, title='Arriving at the Grand Line')}},
             15: {'episodes': {1: _ep(1001, title='Something Else Entirely Here')}}}
    return Catalogue(dvd, {AIRED: aired})


def _r(title, season, episode=None, group=None):
    info = {'season_episode_info': {'seasons': [season], 'episodes': [episode] if episode else []}}
    if group:
        info['group'] = group
    return {'original_title': title, 'title': title, 'parsed_info': info}


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ReleaseNumberingStore(os.path.join(self.tmp.name, 'release_numbering.json'))

    def tearDown(self):
        self.tmp.cleanup()


class CatalogueTests(unittest.TestCase):
    def test_joins_numberings_by_id_and_bridge(self):
        cat = _kai()
        self.assertEqual(cat.position_in(AIRED, 5, 1), (2, 1))
        self.assertEqual(cat.position_in(BD, 6, 2), (6, 3))   # one off
        self.assertEqual(cat.own_of(BD, 2, 1), (2, 1))         # Namek
        self.assertIsNone(cat.own_of(BD, 6, 23))               # no own episode it joins
        self.assertTrue(cat.exists(BD, 6, 23))

    def test_search_positions_are_distinct(self):
        cat = _kai()
        # BD S05E01 is the own S05E01: searched once
        self.assertEqual(cat.search_positions(5, 1), [(AIRED, (2, 1)), (OWN, (5, 1))])
        self.assertEqual(cat.search_positions(6, 2, preferred=[BD]),
                         [(AIRED, (2, 21)), (OWN, (6, 2)), (BD, (6, 3))])

    def test_episode_missing_from_a_numbering_has_no_position(self):
        cat = _kai()
        self.assertIsNone(cat.position_in(AIRED, 2, 1) and cat.position_in('tvdb:absolute', 2, 1))
        self.assertEqual([n for n, _ in cat.search_positions(2, 1)], [AIRED, OWN])

    def test_title_confirms(self):
        self.assertTrue(title_confirms(f'Dragon Ball Kai S02E01 {BUU_1} 1080p', [BUU_1]))
        self.assertFalse(title_confirms('Dragon.Ball.Z.Kai.S02E01.iNTERNAL.REAL.1080p.BluRay.x264-TENEIGHTY', [BUU_1]))
        self.assertFalse(title_confirms('Show S01E05 Episode 5 1080p', ['Episode 5']))


class ResolveTests(StoreCase):
    def resolve(self, cat, result, season, episode):
        return resolve_release(cat, 'tt1409055', result, season, episode, store=self.store)

    def test_unknown_group_both_ways_needs_the_title(self):
        # The 11-20 case: US "S02E01" is Namek in DVD order, Buu in aired.
        numbering, why = self.resolve(_kai(), _r('Dragon.Ball.Z.Kai.S02E01.1080p.BluRay.x264-TENEIGHTY', 2, 1), 5, 1)
        self.assertIsNone(numbering)
        self.assertIn("doesn't name the episode", why)
        numbering, _ = self.resolve(_kai(), _r(f'Dragon Ball Kai S02E01 {BUU_1} 1080p', 2, 1), 5, 1)
        self.assertEqual(numbering, AIRED)

    def test_own_numbers_no_other_numbering_has(self):
        numbering, _ = self.resolve(_kai(), _r('Dragon.Ball.Z.Kai.S05E01.1080p.BluRay-W4F', 5, 1), 5, 1)
        self.assertEqual(numbering, OWN)

    def test_numbers_only_an_uncommon_numbering_has(self):
        # "S06E03": own S06 stops at E02, aired has no S06; only the Blu-ray fits
        numbering, _ = self.resolve(_kai(), _r('Dragon.Ball.Z.Kai.S06E03.1080p-TABULARiA', 6, 3), 6, 2)
        self.assertEqual(numbering, BD)

    def test_group_seen_with_japanese_numbers_reads_as_aired(self):
        cat = _kai()
        learn_from_releases(cat, 'tt1409055', [_r('Dragon.Ball.Kai.S02E20.1080p-JPGRP', 2, 20)], store=self.store)
        numbering, _ = self.resolve(cat, _r('Dragon.Ball.Kai.S02E01.1080p-JPGRP', 2, 1), 5, 1)
        self.assertEqual(numbering, AIRED)

    def test_group_seen_with_blu_ray_numbers_reads_as_blu_ray(self):
        cat = _kai()
        learn_from_releases(cat, 'tt1409055', [_r('Dragon.Ball.Z.Kai.S06E23.1080p-TABULARiA', 6, 23)],
                            store=self.store)
        # Its S02E01 is Namek, not the Buu saga's first episode
        numbering, why = self.resolve(cat, _r('Dragon.Ball.Z.Kai.S02E01.1080p-TABULARiA', 2, 1), 5, 1)
        self.assertIsNone(numbering)
        self.assertIn('another episode', why)
        numbering, _ = self.resolve(cat, _r('Dragon.Ball.Z.Kai.S02E01.1080p-TABULARiA', 2, 1), 2, 1)
        self.assertEqual(numbering, BD)

    def test_episode_not_joined_to_the_show_has_no_say(self):
        # Blu-ray S06E01 joins no own episode: the release is read by the others
        numbering, why = self.resolve(_kai(), _r('Dragon.Ball.Z.Kai.S06E01.1080p-X', 6, 1), 6, 1)
        self.assertEqual(numbering, OWN)

    def test_numbers_in_no_numbering_are_rejected(self):
        numbering, why = self.resolve(_kai(), _r('Dragon.Ball.Kai.S09E01.1080p', 9, 1), 5, 1)
        self.assertIsNone(numbering)
        self.assertIn('none of', why)

    def test_absolute_numbers_pass(self):
        r = {'original_title': 'Dragon Ball Kai - 99 [1080p]',
             'parsed_info': {'season_episode_info': {'seasons': [], 'episodes': [99]}}}
        self.assertEqual(self.resolve(_kai(), r, 5, 1)[0], OWN)

    def test_season_pack_both_ways_needs_a_group_profile(self):
        # US "S02" pack: DVD S02 (Namek) or aired S02 (Buu): not this one unless known
        self.assertIsNone(self.resolve(_kai(), _r('Dragon.Ball.Z.Kai.S02.1080p-TENEIGHTY', 2), 5, 1)[0])
        learn_from_releases(_kai(), 'tt1409055', [_r('Dragon.Ball.Kai.S02E20-JPGRP', 2, 20)], store=self.store)
        self.assertEqual(self.resolve(_kai(), _r('Dragon.Ball.Kai.S02.1080p-JPGRP', 2), 5, 1)[0], AIRED)

    def test_one_piece(self):
        cat = _one_piece()
        self.assertEqual(self.resolve(cat, _r('One.Piece.S13E41.1080p', 13, 41), 15, 1)[0], AIRED)
        self.assertIsNone(self.resolve(cat, _r('One.Piece.S15E01.1080p', 15, 1), 15, 1)[0])
        self.assertEqual(self.resolve(cat, _r('One Piece S15E01 Arriving at the Grand Line 1080p', 15, 1), 15, 1)[0],
                         OWN)

    def test_one_stray_release_doesnt_rule_a_numbering_out(self):
        cat = _kai()
        releases = [_r(f'Dragon.Ball.Kai.S05E0{e}-W4F', 5, e) for e in (1, 2)] * 3 + \
                   [_r('Dragon.Ball.Kai.S06E23-W4F', 6, 23)]
        learn_from_releases(cat, 'tt1409055', releases, store=self.store)
        # 3 distinct titles + 1 stray: own lacks 1 of 3 -> ruled out (1*5 > 3)
        entry = self.store.groups('tt1409055')['w4f']
        self.assertEqual(entry['seen'], 3)
        many = [_r(f'Dragon.Ball.Kai.S05E0{e}.v{i}-W4F', 5, e) for e in (1, 2) for i in range(5)]
        learn_from_releases(cat, 'tt1409055', many, store=self.store)
        self.assertIn(OWN, eom.group_numberings(cat, self.store.groups('tt1409055')['w4f']) or {OWN})

    def test_profiles_persist(self):
        learn_from_releases(_kai(), 'tt1409055', [_r('Dragon.Ball.Z.Kai.S06E23-TABULARiA', 6, 23)], store=self.store)
        self.store.save(force=True)
        again = ReleaseNumberingStore(self.store.path)
        self.assertEqual(again.groups('tt1409055')['tabularia']['seen'], 1)


class FamilyAndFitTests(StoreCase):
    def test_release_family_without_a_group(self):
        self.assertEqual(eom.release_family('Dragon.Ball.Kai.S02E02.BDRip.Dual.Audio.1080p'),
                         '~dragon ball kai|bdrip dual audio')
        self.assertEqual(eom.release_family('Dragon.Ball.Kai.S02E36.BDRip.Dual.Audio.720p.mkv'),
                         '~dragon ball kai|bdrip dual audio')
        self.assertEqual(eom.release_family('Dragon.Ball.Z.Kai.S06E23.1080p-TABULARiA'), 'tabularia')

    def test_exact_season_end_settles_between_uncommon_numberings(self):
        bd2 = {6: {'episodes': {1: _ep(tmdb=8600), 2: _ep(tmdb=9601), 3: _ep(tmdb=9602),
                                **{e: _ep(tmdb=8600 + e) for e in range(4, 31)}}}}
        cat = _kai()
        cat2 = Catalogue({k: {'episodes': {e: dict(ep) for (s, e), ep in cat.eps[OWN].items() if s == k}}
                          for k in (2, 5, 6)},
                         {AIRED: {s: {'episodes': {e: ep for (ss, e), ep in cat.eps[AIRED].items() if ss == s}}
                                  for s in {p[0] for p in cat.eps[AIRED]}},
                          BD: {s: {'episodes': {e: ep for (ss, e), ep in cat.eps[BD].items() if ss == s}}
                               for s in {p[0] for p in cat.eps[BD]}},
                          'tmdb_group:german': {6: {'episodes': {2: _ep(tmdb=9602), 3: _ep(tmdb=9601),
                                                                 **{e: _ep(tmdb=8700 + e) for e in range(4, 31)}}}}},
                         bridge={'9201': '201', '9501': '501', '9502': '502', '9601': '601', '9602': '602'})
        r = _r('Dragon.Ball.Z.Kai.S06E03.1080p-TABULARiA', 6, 3)
        self.assertIsNone(resolve_release(cat2, 'tt1', r, 6, 2, store=self.store)[0])  # BD vs German disagree
        learn_from_releases(cat2, 'tt1', [_r(f'Dragon.Ball.Z.Kai.S06E23.{q}-TABULARiA', 6, 23) for q in ('720p', '1080p', '2160p')],
                            store=self.store)
        self.assertEqual(resolve_release(cat2, 'tt1', r, 6, 2, store=self.store)[0], BD)  # BD's S06 ends at 23

    def test_fan_orders_are_not_release_numberings(self):
        cat = _kai()
        cat.fan_orders.add(BD)
        self.assertIsNone(resolve_release(cat, 'tt1', _r('Dragon.Ball.Z.Kai.S06E03-X', 6, 3), 6, 2,
                                          store=self.store)[0])


class RealCaseTests(StoreCase):
    """Cases from replaying the live library through the resolver (12-02)."""

    def test_titles_match_as_release_names_write_them(self):
        self.assertTrue(title_confirms('Pokemon.S01E36.Dittos.Mysterious.Mansion.DUBBED-SRS', ["Ditto's Mysterious Mansion"]))
        self.assertTrue(title_confirms('Pokemon.S05E64.Hoenn.Alone.DUBBED-SRS', ['Hoenn Alone!']))
        self.assertTrue(title_confirms('Pokémon.S18E44.Cloudy.Fate', ['Pokemon Cloudy Fate']))
        self.assertFalse(title_confirms('Show.S01E01.The.End.1080p', ['The End']))

    def test_title_wins_over_numbers(self):
        # SRS numbers Pokémon in US TV order but names the episode
        cat = Catalogue({1: {'episodes': {35: _ep(135, title='Pikachus Goodbye Forever'),
                                         36: _ep(136, title='The Bridge Bike Gang')}}},
                        {AIRED: {1: {'episodes': {35: _ep(135, title='Pikachus Goodbye Forever'),
                                                  36: _ep(136, title='The Bridge Bike Gang')}}}})
        r = _r('Pokemon.S01E35.The.Bridge.Bike.Gang.DUBBED.1080p.WEBRip-SRS', 1, 35)
        numbering, _ = resolve_release(cat, 'tt1', r, 1, 36, store=self.store)
        self.assertEqual(numbering, eom.TITLE)
        # ...but not a title that is the episode its numbers name
        r = _r('Pokemon.S01E35.Pikachus.Goodbye.Forever.SRS', 1, 35)
        self.assertIsNone(resolve_release(cat, 'tt1', r, 1, 36, store=self.store)[0])

    def test_wrong_season_release_with_its_title_is_rejected(self):
        # Live S21E01 held XY's "Cloudy Fate, Bright Future!" (S18E44)
        cat = Catalogue({18: {'episodes': {44: _ep(1844, title='Cloudy Fate, Bright Future!')}},
                         21: {'episodes': {1: _ep(2101, title='A Dream Encounter!')}}},
                        {AIRED: {21: {'episodes': {1: _ep(2101, title='A Dream Encounter!')}},
                                 18: {'episodes': {44: _ep(2101, title='A Dream Encounter!')}}}})
        r = _r('Pokémon.S18E44.Cloudy.Fate,.Bright.Future!.1080p', 18, 44)
        self.assertIsNone(resolve_release(cat, 'tt1', r, 21, 1, store=self.store)[0])

    def test_tmdb_id_contradicted_by_title_is_rejoined(self):
        own = {1: {'episodes': {38: _ep(138, title='Electric Soldier Porygon'),
                                66: _ep(166, title='Snow Way Out'),
                                70: _ep(170, title='Make Room for Gloom')}}}
        # TMDB's episode "Snow Way Out!" carries the TVDB ID of "Make Room for Gloom"
        group = {1: {'episodes': {38: _ep(tmdb=938, title='Snow Way Out!')}}}
        cat = Catalogue(own, {AIRED: own, 'tmdb_group:us': group}, bridge={'938': '170'})
        self.assertEqual(cat.own_of('tmdb_group:us', 1, 38), (1, 66))
        self.assertEqual(cat.join_fixes, {'tmdb_group:us': 1})

    def test_differently_translated_title_keeps_its_id_join(self):
        own = {2: {'episodes': {1: _ep(201, title='The Spaceship that Leaves for Namek')}}}
        group = {2: {'episodes': {1: _ep(tmdb=9201, title='Departure for Namek')}}}
        cat = Catalogue(own, {AIRED: own, BD: group}, bridge={'9201': '201'})
        self.assertEqual(cat.own_of(BD, 2, 1), (2, 1))

    def test_other_shows_in_a_search_teach_nothing(self):
        # Live 12-02: "Dragon Ball Kai S02" also found Dragon Ball Super releases
        cat = _kai()
        cat.show_titles = ['Dragon Ball Kai', 'Dragon Ball Z Kai']
        self.assertTrue(eom.is_show_release(cat, 'Dragon.Ball.Z.Kai.S02E17.1080p-AAF'))
        self.assertTrue(eom.is_show_release(cat, 'Dragon.Ball.Kai.2009.S02E17.1080p'))
        self.assertFalse(eom.is_show_release(cat, 'Dragon.Ball.Super.S01E08.1080p-RAPTA'))
        self.assertFalse(eom.is_show_release(cat, 'Dragon.Ball.Super.Beerus.S01E03.CR.WEB-DL'))
        learn_from_releases(cat, 'tt1409055', [_r('Dragon.Ball.Super.S02E40.1080p-RAPTA', 2, 40)], store=self.store)
        self.assertNotIn('rapta', self.store.groups('tt1409055'))

    def test_absolute_name_is_not_season_one(self):
        info = {'seasons': [], 'episodes': [955], 'season_episode_info': {'seasons': [1], 'episodes': [955]}}
        self.assertEqual(eom.release_positions(info), ([], [955]))


class PackFileTests(StoreCase):
    def test_pack_numbering_from_its_files(self):
        files = [{'path': f'Dragon.Ball.Z.Kai.S06E{e:02d}-TABULARiA.mkv',
                  'parsed_info': {'seasons': [6], 'episodes': [e]}} for e in (1, 2, 3, 23)]
        self.assertEqual(release_numbering_for_files(_kai(), 'tt1409055', files, store=self.store), BD)

    def test_pack_both_ways_takes_the_common_numbering(self):
        files = [{'path': 'Dragon.Ball.Kai.S02E01.mkv', 'parsed_info': {'seasons': [2], 'episodes': [1]}}]
        self.assertEqual(release_numbering_for_files(_kai(), 'tt1409055', files, store=self.store), OWN)


class ScrapeTests(StoreCase):
    def run_scrape(self, cat, by_position, season=5, episode=1, multi=False, probe=None):
        calls, passes_seen = [], []
        self.probes = []

        def fake_probe(cat_, imdb_id, tmdb_id, title, year, genres, season_number, episode_number=None):
            self.probes.append((season_number, episode_number))
            releases = (probe or {}).get((season_number, episode_number), [])
            return learn_from_releases(cat_, imdb_id, releases, store=self.store)

        def fake_once(**kw):
            pos = kw.get('search_position')
            calls.append((kw.get('order_numbering'), tuple(pos) if pos else None))
            passes_seen.append(current_numbering_pass())
            return [dict(r) for r in by_position.get(tuple(pos) if pos else None, [])], []

        with mock.patch.object(eom, 'order_mapping', return_value=cat), \
             mock.patch.object(eom, 'release_numbering_store', self.store), \
             mock.patch.object(scraper_mod, '_scrape_once', side_effect=fake_once), \
             mock.patch.object(scraper_mod, '_probe_release_numbering', side_effect=fake_probe):
            results, filtered_out = scraper_mod.scrape('tt1409055', '61709', 'Dragon Ball Kai', 2009, 'episode',
                                                       '1080p', season, episode, multi=multi)
        self.assertEqual([c[0] for c in calls], passes_seen)  # the pass is visible to filter_results
        return results, filtered_out, calls

    def test_kai_searches_every_numbering_and_reads_each_release(self):
        results, filtered_out, calls = self.run_scrape(_kai(), {
            (2, 1): [_r('Dragon.Ball.Z.Kai.S02E01.1080p.BluRay.x264-TENEIGHTY', 2, 1),
                     _r(f'Dragon Ball Kai S02E01 {BUU_1} 1080p', 2, 1)],
            (5, 1): [_r('Dragon.Ball.Z.Kai.S05E01.1080p.BluRay.x264-W4F', 5, 1)]})
        self.assertEqual(calls, [(AIRED, (2, 1)), (OWN, (5, 1))])
        self.assertEqual(sorted((r['original_title'], r['order_numbering'], tuple(r['order_position']))
                                for r in results),
                         [(f'Dragon Ball Kai S02E01 {BUU_1} 1080p', AIRED, (2, 1)),
                          ('Dragon.Ball.Z.Kai.S05E01.1080p.BluRay.x264-W4F', OWN, (5, 1))])
        self.assertEqual([r['original_title'] for r in filtered_out],
                         ['Dragon.Ball.Z.Kai.S02E01.1080p.BluRay.x264-TENEIGHTY'])
        self.assertTrue(filtered_out[0]['filter_reason'].startswith('Episode order:'))

    def test_learnt_blu_ray_numbering_is_searched_and_used(self):
        learn_from_releases(_kai(), 'tt1409055', [_r('Dragon.Ball.Z.Kai.S06E23-TABULARiA', 6, 23)], store=self.store)
        results, _, calls = self.run_scrape(_kai(), {
            (6, 3): [_r('Dragon.Ball.Z.Kai.S06E03.1080p-TABULARiA', 6, 3)]}, season=6, episode=2)
        self.assertEqual(calls, [(AIRED, (2, 21)), (OWN, (6, 2)), (BD, (6, 3))])
        self.assertEqual([(r['order_numbering'], r['order_position']) for r in results], [(BD, [6, 3])])

    def test_results_from_a_scrape_teach_the_next(self):
        self.run_scrape(_kai(), {(2, 1): [_r('Dragon.Ball.Kai.S02E20.1080p-JPGRP', 2, 20)]})
        results, _, _ = self.run_scrape(_kai(), {(2, 1): [_r('Dragon.Ball.Kai.S02E01.1080p-JPGRP', 2, 1)]})
        self.assertEqual([r['order_numbering'] for r in results], [AIRED])

    def test_same_release_from_two_searches_is_kept_once(self):
        r = _r('Dragon.Ball.Z.Kai.S05E01.1080p-W4F', 5, 1)
        r['info_hash'] = 'ABC'
        results, _, _ = self.run_scrape(_kai(), {(2, 1): [r], (5, 1): [r]})
        self.assertEqual(len(results), 1)

    def test_sorted_by_score_across_searches(self):
        low = dict(_r('Dragon.Ball.Z.Kai.S05E01.720p-W4F', 5, 1), score_breakdown={'total_score': 10})
        high = dict(_r(f'Dragon Ball Kai S02E01 {BUU_1} 1080p', 2, 1), score_breakdown={'total_score': 90})
        results, _, _ = self.run_scrape(_kai(), {(2, 1): [high], (5, 1): [low]})
        self.assertEqual([r['score_breakdown']['total_score'] for r in results], [90, 10])

    def test_probe_searches_the_episode_only_longer_seasons_have(self):
        # TENEIGHTY's "S02E01" could be aired (Buu) or DVD (Namek). Season 2
        # ends at E1 (Blu-ray fixture), E21 (aired) or E26 (DVD): the probe
        # searches S02E21 and S02E26, and TENEIGHTY has an S02E26, so it
        # isn't numbering by aired: its S02E01 is Namek.
        teneighty = _r('Dragon.Ball.Z.Kai.S02E01.1080p.BluRay.x264-TENEIGHTY', 2, 1)
        cat = _kai()
        cat.eps[OWN].update({(2, e): {} for e in range(2, 27)})
        cat.by_season[OWN][2] = list(range(1, 27))
        probe = {(2, 26): [_r(f'Dragon.Ball.Z.Kai.S02E26.{q}.BluRay.x264-TENEIGHTY', 2, 26)
                           for q in ('720p', '1080p')]}
        results, filtered_out, _ = self.run_scrape(cat, {(2, 1): [teneighty]}, probe=probe)
        self.assertEqual(sorted(self.probes), [(2, 21), (2, 26)])
        self.assertEqual(results, [])
        self.assertIn("another episode in own", filtered_out[-1]['filter_reason'])
        self.run_scrape(cat, {(2, 1): [teneighty]}, probe=probe)
        self.assertEqual(self.probes, [])  # not again within the week

    def test_probe_catches_a_blu_ray_group_reading_as_dvd(self):
        # Live 12-02: TABULARiA's "S06E03" (US Blu-ray = DVD S06E02) was kept as
        # DVD S06E03, because S06E03 exists in both. The probe for S06E23 shows
        # TABULARiA's season 6 is the Blu-ray's.
        dvd = {6: {'episodes': {e: _ep(600 + e) for e in range(1, 19)}}}
        aired = {2: {'episodes': {20 + e: _ep(600 + e) for e in range(1, 19)}}}
        bd = {6: {'episodes': {e: _ep(tmdb=9600 + e) for e in range(1, 24)}}}
        bridge = {str(9600 + e): str(600 + e - 1) for e in range(2, 20)}  # BD E(n) = DVD E(n-1)
        cat = Catalogue(dvd, {AIRED: aired, BD: bd}, bridge=bridge)
        self.assertEqual(cat.own_of(BD, 6, 3), (6, 2))
        tab = _r('Dragon.Ball.Z.Kai.S06E03.1080p.BluRay.x264-TABULARiA', 6, 3)
        probe = {(6, 23): [_r(f'Dragon.Ball.Z.Kai.S06E23.{q}.BluRay.x264-TABULARiA', 6, 23)
                           for q in ('720p', '1080p', '2160p')]}
        results, filtered_out, _ = self.run_scrape(cat, {(6, 3): [tab]}, season=6, episode=3, probe=probe)
        self.assertEqual(self.probes, [(6, 23)])
        self.assertEqual(results, [])
        self.assertIn('another episode', filtered_out[-1]['filter_reason'])
        # and its "S06E03" is taken for DVD S06E02
        self.assertEqual(resolve_release(cat, 'tt1409055', tab, 6, 2, store=self.store)[0], BD)

    def test_season_probed_for_one_end_still_probes_another(self):
        # Live 12-03: an earlier scrape probed season 6 at the ends its releases
        # pointed to; TABULARiA's S06E03 later needed S06E23, which was skipped
        # because the whole season counted as probed. Probes are per end now.
        dvd = {6: {'episodes': {e: _ep(600 + e) for e in range(1, 19)}}}
        aired = {2: {'episodes': {20 + e: _ep(600 + e) for e in range(1, 19)}}}
        bd = {6: {'episodes': {e: _ep(tmdb=9600 + e) for e in range(1, 24)}}}
        bridge = {str(9600 + e): str(600 + e - 1) for e in range(2, 20)}
        cat = Catalogue(dvd, {AIRED: aired, BD: bd}, bridge=bridge)
        self.store.mark_probed('tt1409055', 6, 18)
        tab = _r('Dragon.Ball.Z.Kai.S06E03.1080p.BluRay.x264-TABULARiA', 6, 3)
        probe = {(6, 23): [_r(f'Dragon.Ball.Z.Kai.S06E23.{q}.BluRay.x264-TABULARiA', 6, 23)
                           for q in ('720p', '1080p', '2160p')]}
        results, _, _ = self.run_scrape(cat, {(6, 3): [tab]}, season=6, episode=3, probe=probe)
        self.assertEqual(self.probes, [(6, 23)])
        self.assertEqual(results, [])
        self.run_scrape(cat, {(6, 3): [tab]}, season=6, episode=3, probe=probe)
        self.assertEqual(self.probes, [])  # that end not again within the week

    def test_probe_picks_the_end_past_the_common_numbering(self):
        # Kai's season 6 ends at E6/E10/E14 (fan-ish), E18 (DVD), E23 (Blu-ray), E33, E69
        own = {6: {'episodes': {e: _ep(600 + e) for e in range(1, 19)}}}
        others = {f'tvdb:x{end}': {6: {'episodes': {e: _ep(600 + e) for e in range(1, end + 1)}}}
                  for end in (6, 10, 14, 23, 33, 69)}
        cat = Catalogue(own, {AIRED: {1: {'episodes': {1: _ep(1)}}}, **others})
        tab = [_r('Dragon.Ball.Z.Kai.S06E03.1080p-TABULARiA', 6, 3)]
        self.assertEqual(eom.probe_episodes(cat, 'tt1', tab, 6, store=self.store)[:2], [23, 18])

    def test_season_ends_skip_fan_orders(self):
        cat = _kai()
        self.assertEqual(cat.season_ends(6), [2, 23])
        cat.fan_orders.add(BD)
        self.assertEqual(cat.season_ends(6), [2])

    def test_default_order_is_one_untagged_pass(self):
        results, _, calls = self.run_scrape(None, {None: [_r('Show.S05E01.1080p', 5, 1)]})
        self.assertEqual(calls, [(None, None)])
        self.assertNotIn('order_numbering', results[0])

    def test_episode_missing_from_the_own_list_is_one_untagged_pass(self):
        _, _, calls = self.run_scrape(_kai(), {}, season=7, episode=1)
        self.assertEqual(calls, [(None, None)])

    def test_season_pack_search_is_one_pass(self):
        _, _, calls = self.run_scrape(_kai(), {}, multi=True)
        self.assertEqual(calls, [(None, None)])


if __name__ == '__main__':
    unittest.main()
