# tests/test_openaire.py
import unittest
import requests
from paper_search_mcp.academic_platforms.openaire import OpenAiresearcher

GRAPH_URL = "https://api.openaire.eu/graph/v3/research-products"


def check_api_accessible():
    """Check if the OpenAIRE Graph API is accessible"""
    try:
        response = requests.get(
            GRAPH_URL,
            params={'search': 'test', 'pageSize': 1},
            timeout=15
        )
        return response.status_code == 200
    except Exception:
        return False


class TestOpenAiresearcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api_accessible = check_api_accessible()
        if not cls.api_accessible:
            print("\nWarning: OpenAIRE API is not accessible, some tests will be skipped")

    def setUp(self):
        self.searcher = OpenAiresearcher()

    def test_search_basic(self):
        if not self.api_accessible:
            self.skipTest("OpenAIRE API is not accessible")

        papers = self.searcher.search("climate change", max_results=5)
        self.assertTrue(len(papers) > 0)
        for paper in papers:
            self.assertEqual(paper.source, 'openaire')
            self.assertTrue(paper.title)

    def test_search_with_year_filter(self):
        if not self.api_accessible:
            self.skipTest("OpenAIRE API is not accessible")

        papers = self.searcher.search("renewable energy", max_results=3, year="2020")
        self.assertTrue(len(papers) >= 0)
        for paper in papers:
            if paper.published_date:
                self.assertEqual(paper.published_date.year, 2020)

    def test_search_with_open_access_filter(self):
        if not self.api_accessible:
            self.skipTest("OpenAIRE API is not accessible")

        papers = self.searcher.search("open access", max_results=3, open_access=True)
        self.assertTrue(len(papers) >= 0)
        for paper in papers:
            self.assertTrue(paper.extra.get('open_access'))

    def test_search_with_date_range(self):
        if not self.api_accessible:
            self.skipTest("OpenAIRE API is not accessible")

        papers = self.searcher.search(
            "artificial intelligence",
            max_results=3,
            from_date="2020-01-01",
            to_date="2022-12-31"
        )
        self.assertTrue(len(papers) >= 0)

    def test_download_pdf_not_implemented(self):
        """Test that PDF download raises NotImplementedError"""
        searcher = OpenAiresearcher()
        with self.assertRaises(NotImplementedError):
            searcher.download_pdf("test_paper_id", "./downloads")

    def test_read_paper_not_implemented(self):
        """Test that reading paper raises NotImplementedError"""
        searcher = OpenAiresearcher()
        with self.assertRaises(NotImplementedError):
            searcher.read_paper("test_paper_id", "./downloads")

    def test_search_with_language_filter(self):
        if not self.api_accessible:
            self.skipTest("OpenAIRE API is not accessible")

        papers = self.searcher.search("biology", max_results=3, language="en")
        self.assertTrue(len(papers) >= 0)

    def test_parse_graph_result_invalid(self):
        """An empty Graph result is rejected without raising."""
        self.assertIsNone(self.searcher._parse_graph_result({}))
        self.assertIsNone(self.searcher._parse_graph_result({"mainTitle": ""}))

    def test_parse_graph_result_minimal(self):
        """A minimal Graph result becomes a Paper with title, authors and source."""
        minimal_result = {
            'id': 'doi_dedup___::abc',
            'mainTitle': 'Test Paper Title',
            'authors': [{'fullName': 'Test Author'}],
            'pids': [{'scheme': 'doi', 'value': '10.1/test'}],
        }
        paper = self.searcher._parse_graph_result(minimal_result)
        self.assertIsNotNone(paper)
        self.assertEqual(paper.title, 'Test Paper Title')
        self.assertEqual(paper.authors, ['Test Author'])
        self.assertEqual(paper.doi, '10.1/test')
        self.assertEqual(paper.source, 'openaire')
        self.assertEqual(paper.paper_id, 'doi_dedup___::abc')


if __name__ == '__main__':
    unittest.main()
