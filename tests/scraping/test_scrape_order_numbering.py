"""scrape() for a show set to another episode order searches its own numbers
first, then the aired ones, and keeps a release from a pass whose numbers are
another episode in the other numbering only when it confirms the episode.

Dragon Ball Kai (DVD order, 2026-12-02): DVD S05E01 is aired S02E01. The
aired-only search found US "Dragon.Ball.Z.Kai.S02E01...TENEIGHTY", which is
the US Blu-ray's season 2 (Namek, DVD S02E01), and 9 Buu-saga episodes got
Namek episodes. Its own S05E01 has no aired season 5, so the English
"S05E01" releases are safe to take.
"""
import unittest
from unittest import mock

import database  # noqa: F401 - app import order
from scraper import scraper as scraper_mod
from scraper.functions.episode_order_mapping import OrderMapping, current_numbering_pass, title_confirms


def _kai_mapping():
    # DVD order: S02 = Namek (ids 2xx), S05 = Buu saga (ids 5xx).
    dvd = {2: {'episodes': {1: {'tvdb_id': 201, 'title': 'The Spaceship that Leaves for Namek'}}},
           5: {'episodes': {1: {'tvdb_id': 501, 'title': 'Seven Years Later! Starting Today, Gohan is a High School Student'},
                            2: {'tvdb_id': 502, 'title': 'A New Hero, Great Saiyaman, is Born!'}}}}
    # Aired: S01 holds Namek, S02 = the Buu saga (Final Chapters).
    aired = {1: {'episodes': {27: {'tvdb_id': 201, 'title': 'The Spaceship that Leaves for Namek'}}},
             2: {'episodes': {1: {'tvdb_id': 501, 'title': 'Seven Years Later! Starting Today, Gohan is a High School Student'},
                             2: {'tvdb_id': 502, 'title': 'A New Hero, Great Saiyaman, is Born!'}}}}
    return OrderMapping(dvd, aired)


def _one_piece_mapping():
    # DVD S15E01 is aired S13E41, and aired has an S15E01 too (another episode).
    dvd = {15: {'episodes': {1: {'tvdb_id': 941, 'title': 'Arriving at the Grand Line'}}}}
    aired = {13: {'episodes': {41: {'tvdb_id': 941, 'title': 'Arriving at the Grand Line'}}},
             15: {'episodes': {1: {'tvdb_id': 1001, 'title': 'Something Else Entirely Here'}}}}
    return OrderMapping(dvd, aired)


def _r(title, season, episode):
    return {'original_title': title, 'title': title,
            'parsed_info': {'season_episode_info': {'seasons': [season], 'episodes': [episode]}}}


class MappingTests(unittest.TestCase):
    def test_kai_numbering_ambiguity(self):
        m = _kai_mapping()
        self.assertFalse(m.numbering_ambiguous('own', 5, 1))   # no aired S05
        self.assertTrue(m.numbering_ambiguous('aired', 5, 1))  # aired S02E01 = DVD S02E01 (Namek)

    def test_one_piece_numbering_ambiguity(self):
        m = _one_piece_mapping()
        self.assertTrue(m.numbering_ambiguous('own', 15, 1))    # aired S15E01 is another episode
        self.assertFalse(m.numbering_ambiguous('aired', 15, 1))  # no DVD S13

    def test_title_confirms(self):
        titles = ['Seven Years Later! Starting Today, Gohan is a High School Student']
        self.assertTrue(title_confirms('Dragon Ball Kai S02E01 Seven Years Later Starting Today Gohan is a '
                                       'High School Student 1080p', titles))
        self.assertFalse(title_confirms('Dragon.Ball.Z.Kai.S02E01.iNTERNAL.REAL.1080p.BluRay.x264-TENEIGHTY', titles))
        self.assertFalse(title_confirms('Show S01E05 Episode 5 1080p', ['Episode 5']))


class ScrapePassTests(unittest.TestCase):
    def run_scrape(self, mapping, by_pass, season=5, episode=1):
        calls, passes_seen = [], []

        def fake_once(**kw):
            calls.append(kw.get('order_numbering'))
            passes_seen.append(current_numbering_pass())
            return [dict(r) for r in by_pass.get(kw.get('order_numbering'), [])], []

        with mock.patch('scraper.functions.episode_order_mapping.order_mapping', return_value=mapping), \
             mock.patch.object(scraper_mod, '_scrape_once', side_effect=fake_once):
            results, filtered_out = scraper_mod.scrape('tt1409055', '61709', 'Dragon Ball Kai', 2009, 'episode',
                                                       '1080p', season, episode)
        self.assertEqual(calls, passes_seen)  # the pass is visible to filter_results
        return results, filtered_out, calls

    def test_kai_takes_own_numbered_release_and_skips_aired_pass(self):
        results, _, calls = self.run_scrape(_kai_mapping(), {
            'own': [_r('Dragon.Ball.Z.Kai.S05E01.1080p.BluRay.x264-W4F', 5, 1)],
            'aired': [_r('Dragon.Ball.Z.Kai.S02E01.iNTERNAL.REAL.1080p.BluRay.x264-TENEIGHTY', 2, 1)]})
        self.assertEqual(calls, ['own'])
        self.assertEqual([(r['original_title'], r['order_numbering']) for r in results],
                         [('Dragon.Ball.Z.Kai.S05E01.1080p.BluRay.x264-W4F', 'own')])

    def test_kai_aired_release_without_title_is_rejected(self):
        # The 11-20 case: nothing by the own numbers, and the US S02E01 is a Namek episode.
        results, filtered_out, calls = self.run_scrape(_kai_mapping(), {
            'own': [],
            'aired': [_r('Dragon.Ball.Z.Kai.S02E01.iNTERNAL.REAL.1080p.BluRay.x264-TENEIGHTY', 2, 1)]})
        self.assertEqual(calls, ['own', 'aired'])
        self.assertEqual(results, [])
        self.assertIn('another episode', filtered_out[0]['filter_reason'])

    def test_one_piece_own_numbers_need_confirming(self):
        # Nothing by the aired numbers; "S15E01" is aired S15E01, another episode.
        results, _, calls = self.run_scrape(_one_piece_mapping(), {
            'own': [_r('One.Piece.S15E01.1080p', 15, 1),
                    _r('One Piece S15E01 Arriving at the Grand Line 1080p', 15, 1)],
            'aired': []}, season=15, episode=1)
        self.assertEqual(calls, ['aired', 'own'])
        self.assertEqual([r['original_title'] for r in results], ['One Piece S15E01 Arriving at the Grand Line 1080p'])

    def test_kai_late_buu_saga_searches_aired_first(self):
        # DVD S07E01 is aired S02E36, and DVD S02 stops before E36. The US
        # Blu-ray's "S07E01" is DVD S07E05 (23-episode seasons), so the own
        # numbers aren't searched while the aired ones find it.
        m = _kai_mapping()
        m.order_eps[(7, 1)] = {'tvdb_id': 7001}
        m.aired_eps[(2, 36)] = {'tvdb_id': 7001}
        m.aired_to_order[(2, 36)] = (7, 1)
        m.order_to_aired[(7, 1)] = (2, 36)
        results, _, calls = self.run_scrape(m, {
            'own': [_r('Dragon.Ball.Z.Kai.S07E01.1080p.BluRay.x264-TABULARiA', 7, 1)],
            'aired': [_r('Dragon.Ball.Kai.S02E36.BDRip.Dual.Audio.1080p', 2, 36)]}, season=7, episode=1)
        self.assertEqual(calls, ['aired'])
        self.assertEqual([r['original_title'] for r in results], ['Dragon.Ball.Kai.S02E36.BDRip.Dual.Audio.1080p'])

    def test_kai_aired_release_naming_the_episode_is_kept(self):
        title = 'Dragon Ball Kai - S02E01 - Seven Years Later! Starting Today, Gohan is a High School Student [1080p]'
        absolute = {'original_title': 'Dragon Ball Kai - 99 [1080p]', 'title': 'Dragon Ball Kai - 99 [1080p]',
                    'parsed_info': {'season_episode_info': {'seasons': [], 'episodes': [99]}}}
        results, _, _ = self.run_scrape(_kai_mapping(), {'own': [], 'aired': [_r(title, 2, 1), absolute]})
        self.assertEqual([(r['original_title'], r['order_numbering']) for r in results],
                         [(title, 'aired'), ('Dragon Ball Kai - 99 [1080p]', 'aired')])

    def test_one_piece_searches_aired_first(self):
        results, _, calls = self.run_scrape(_one_piece_mapping(), {
            'own': [_r('One.Piece.S15E01.1080p', 15, 1)],
            'aired': [_r('One.Piece.S13E41.1080p', 13, 41)]}, season=15, episode=1)
        self.assertEqual(calls, ['aired'])
        self.assertEqual([(r['original_title'], r['order_numbering']) for r in results],
                         [('One.Piece.S13E41.1080p', 'aired')])

    def test_default_order_is_one_untagged_pass(self):
        results, _, calls = self.run_scrape(None, {None: [_r('Show.S05E01.1080p', 5, 1)]})
        self.assertEqual(calls, [None])
        self.assertNotIn('order_numbering', results[0])

    def test_season_pack_search_is_one_pass(self):
        calls = []
        with mock.patch('scraper.functions.episode_order_mapping.order_mapping', return_value=_kai_mapping()), \
             mock.patch.object(scraper_mod, '_scrape_once',
                               side_effect=lambda **kw: calls.append(kw.get('order_numbering')) or ([], [])):
            scraper_mod.scrape('tt1409055', '61709', 'Dragon Ball Kai', 2009, 'episode', '1080p', 5, 1, multi=True)
        self.assertEqual(calls, [None])


if __name__ == '__main__':
    unittest.main()
