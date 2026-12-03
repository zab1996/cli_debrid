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
    dvd = {15: {'episodes': {1: _ep(941, title='Arriving at the Grand Line')}}}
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
        self.assertIn("doesn't name it", why)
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


class PackFileTests(StoreCase):
    def test_pack_numbering_from_its_files(self):
        files = [{'path': f'Dragon.Ball.Z.Kai.S06E{e:02d}-TABULARiA.mkv',
                  'parsed_info': {'seasons': [6], 'episodes': [e]}} for e in (1, 2, 3, 23)]
        self.assertEqual(release_numbering_for_files(_kai(), 'tt1409055', files, store=self.store), BD)

    def test_pack_both_ways_takes_the_common_numbering(self):
        files = [{'path': 'Dragon.Ball.Kai.S02E01.mkv', 'parsed_info': {'seasons': [2], 'episodes': [1]}}]
        self.assertEqual(release_numbering_for_files(_kai(), 'tt1409055', files, store=self.store), OWN)


class ScrapeTests(StoreCase):
    def run_scrape(self, cat, by_position, season=5, episode=1, multi=False):
        calls, passes_seen = [], []

        def fake_once(**kw):
            pos = kw.get('search_position')
            calls.append((kw.get('order_numbering'), tuple(pos) if pos else None))
            passes_seen.append(current_numbering_pass())
            return [dict(r) for r in by_position.get(tuple(pos) if pos else None, [])], []

        with mock.patch.object(eom, 'order_mapping', return_value=cat), \
             mock.patch.object(eom, 'release_numbering_store', self.store), \
             mock.patch.object(scraper_mod, '_scrape_once', side_effect=fake_once):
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
