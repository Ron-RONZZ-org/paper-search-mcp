# paper_search_mcp/academic_platforms/openaire.py
"""Searcher for OpenAIRE (European Open Access Research Infrastructure).

Uses the OpenAIRE Graph API, the stable parameter-based (V3) endpoint
`https://api.openaire.eu/graph/v3/research-products`. The older
`/search/researchProducts` and `/search/publications` endpoints answer 405 from
the OpenAIRE gateway (checked 2026-12-30) and are no longer called.
"""
from typing import List, Optional, Dict, Any
import requests
import logging
from datetime import datetime

from ..errors import ProviderError
from ..paper import Paper
from ..utils import extract_doi
from .base import PaperSource

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 10.0


class OpenAiresearcher(PaperSource):
    """Searcher for OpenAIRE's Graph API (parameter-based V3 queries)."""

    BASE_URL = "https://api.openaire.eu/graph/v3"
    RESEARCH_PRODUCTS_URL = f"{BASE_URL}/research-products"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = (api_key or "").strip()
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'paper-search-mcp/1.0',
            'Accept': 'application/json'
        })
        if self.api_key:
            self.session.headers.update({'Authorization': f'Bearer {self.api_key}'})

    def search(self, query: str, max_results: int = 10, **kwargs) -> List[Paper]:
        """Search OpenAIRE research products.

        Args:
            query: Search query string
            max_results: Maximum results to return (default: 10)
            **kwargs: Post-hoc filters: year (YYYY or YYYY-YYYY), from_date,
                to_date (both YYYY-MM-DD), open_access, language.

        Raises:
            ProviderError: the Graph API answered non-2xx or could not be read.
        """
        params = {
            'search': query,
            'type': 'publication',
            'pageSize': min(max(max_results * 3, max_results), 100),
        }
        try:
            response = self.session.get(
                self.RESEARCH_PRODUCTS_URL,
                params=params,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise ProviderError("openaire", f"search request failed: {exc}") from exc
        if response.status_code >= 400:
            raise ProviderError(
                "openaire",
                f"search failed: {response.text[:200]}",
                status=response.status_code,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError("openaire", f"search returned invalid JSON: {exc}") from exc

        papers: List[Paper] = []
        for result in data.get("results") or []:
            paper = self._parse_graph_result(result)
            if paper and self._matches_filters(paper, kwargs):
                papers.append(paper)
            if len(papers) >= max_results:
                break
        logger.info("Found %d papers from OpenAIRE for query: %s", len(papers), query)
        return papers

    @staticmethod
    def _parse_date(value: Any) -> Optional[datetime]:
        if not value or not isinstance(value, str):
            return None
        value = value.strip()
        for parser in (
            lambda x: datetime.fromisoformat(x.replace('Z', '+00:00')),
            lambda x: datetime.strptime(x[:10], '%Y-%m-%d'),
            lambda x: datetime(int(x[:4]), 1, 1),
        ):
            try:
                return parser(value)
            except (TypeError, ValueError):
                continue
        return None

    def _matches_filters(self, paper: Paper, filters: Dict[str, Any]) -> bool:
        extra = paper.extra or {}

        year_filter = filters.get('year')
        if year_filter:
            if not paper.published_date:
                return False
            if isinstance(year_filter, str) and '-' in year_filter:
                bounds = year_filter.split('-', 1)
                if len(bounds) == 2 and bounds[0].isdigit() and bounds[1].isdigit():
                    year = paper.published_date.year
                    if year < int(bounds[0]) or year > int(bounds[1]):
                        return False
            elif str(year_filter).isdigit() and paper.published_date.year != int(year_filter):
                return False

        if filters.get('open_access') and not extra.get('open_access'):
            return False

        language = str(filters.get('language', '')).strip().lower()
        if language:
            paper_language = str(extra.get('language', '')).strip().lower()
            if not paper_language or not paper_language.startswith(language):
                return False

        from_date = self._parse_date(str(filters.get('from_date', '')))
        if from_date:
            if not paper.published_date or paper.published_date < from_date:
                return False

        to_date = self._parse_date(str(filters.get('to_date', '')))
        if to_date:
            if not paper.published_date or paper.published_date > to_date:
                return False

        return True

    def _parse_graph_result(self, result: Dict[str, Any]) -> Optional[Paper]:
        """Turn one Graph API research-product object into a Paper, or None."""
        if not isinstance(result, dict):
            return None
        try:
            title = (result.get('mainTitle') or '').strip()
            if not title:
                return None

            authors = [
                str(author.get('fullName')).strip()
                for author in (result.get('authors') or [])
                if isinstance(author, dict) and author.get('fullName')
            ][:20]

            pids = {
                str(pid.get('scheme', '')).lower(): str(pid.get('value', '')).strip()
                for pid in (result.get('pids') or [])
                if isinstance(pid, dict)
            }
            doi = pids.get('doi') or extract_doi(title) or ''
            published_date = self._parse_date(result.get('publicationDate'))

            instance_urls: List[str] = []
            instance_open = False
            for instance in result.get('instances') or []:
                if not isinstance(instance, dict):
                    continue
                instance_urls.extend(
                    url for url in (instance.get('urls') or []) if isinstance(url, str)
                )
                access = instance.get('accessRight') or {}
                if isinstance(access, dict) and 'open' in str(access.get('label', '')).lower():
                    instance_open = True

            pdf_url = ''
            for candidate in instance_urls:
                lowered = candidate.lower()
                if lowered.endswith('.pdf') or '/pdf' in lowered:
                    pdf_url = candidate
                    break

            url = f"https://doi.org/{doi}" if doi else (instance_urls[0] if instance_urls else '')
            paper_id = str(result.get('id') or '').strip()
            if not url:
                url = (
                    f"https://explore.openaire.eu/search/publication?articleId={paper_id}"
                    if paper_id
                    else ''
                )
            if not paper_id:
                paper_id = f"openaire_{hash(title) & 0xffffffff:08x}"

            best_access = result.get('bestAccessRight') or {}
            access_label = ''
            if isinstance(best_access, dict):
                access_label = str(best_access.get('label') or '').strip()
            open_access = instance_open or 'open' in access_label.lower()

            language_info = result.get('language') or {}
            language = ''
            if isinstance(language_info, dict):
                language = str(language_info.get('code') or '').strip()
                if language.lower() in {'und', 'undefined', 'unknown', 'undetermined'}:
                    language = ''

            subjects = [
                str((subject.get('subject') or {}).get('value') or '').strip()
                for subject in (result.get('subjects') or [])
                if isinstance(subject, dict) and isinstance(subject.get('subject'), dict)
            ]
            keywords = [subject for subject in subjects if subject][:10]

            descriptions = result.get('descriptions') or []
            abstract = str(descriptions[0]) if descriptions else ''

            return Paper(
                paper_id=paper_id,
                title=title,
                authors=authors,
                abstract=abstract,
                doi=doi,
                published_date=published_date,
                pdf_url=pdf_url,
                url=url,
                source='openaire',
                keywords=keywords,
                extra={
                    'open_access': open_access,
                    'best_access_right': access_label,
                    'publisher': result.get('publisher') or '',
                    'journal': '',
                    'language': language,
                    'type': result.get('type') or '',
                    'resource_type': result.get('type') or '',
                    'pmid': pids.get('pmid', ''),
                    'pmcid': pids.get('pmc', ''),
                },
            )
        except Exception as exc:
            logger.warning("Error parsing OpenAIRE Graph result: %s", exc)
            return None

    def download_pdf(self, paper_id: str, save_path: str) -> str:
        """OpenAIRE links to open-access versions only; no PDF download."""
        raise NotImplementedError(
            f"{self.__class__.__name__} PDF download not implemented yet. "
            "Use the pdf_url field from search results for direct access."
        )

    def read_paper(self, paper_id: str, save_path: str = "./downloads") -> str:
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support direct paper reading."
        )


if __name__ == "__main__":
    import sys

    searcher = OpenAiresearcher()
    query = sys.argv[1] if len(sys.argv) > 1 else "climate change"
    for paper in searcher.search(query, max_results=5):
        print(paper.title, "|", paper.doi, "|", paper.url)
