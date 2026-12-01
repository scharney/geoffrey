import re
import ads
import datetime
import pandas as pd
import numpy as np
from unidecode import unidecode
from collections import defaultdict

ADS_DEV_KEY = '6YZse6rBJxHGBDvWpkzn4FuX7LVheVL8WQdOolRm'

NAME_ALIASES = {
        ("wang", "yuankun"): "david",
        ("wang", "y"): "david",
        ("li", "zhuofu"): "chester",
        ("li", "z"): "chester",
        ("quinn", "thomas"): "tom",
        ("tzanidakis", "anastasios"): "andy",
    }

def resolve_alias(last, first):
    """Swap an alternate ADS first name for the roster name; otherwise return it unchanged.
    `last` should already be unidecoded and lowercase."""
    tokens = _name_tokens(first)
    if tokens:
        return NAME_ALIASES.get((last, tokens[0]), first)
    return first

def _name_tokens(first):
    """Helps resolve the double first name issue.
    'Mary Ann' -> ['mary', 'ann'], 'M. A.' -> ['m', 'a'], 'Jean-Luc' -> ['jean', 'luc']"""
    return [t for t in re.split(r"[\s.\-]+", unidecode(first).lower()) if t]


def first_name_matches(ads_first, roster_first):
    """Helps resolve the double first name issue
    Compare token by token; an initial on either side matches any name starting with that letter.
    Extra tokens on one side (e.g. a middle name) are ignored."""
    ads, roster = _name_tokens(ads_first), _name_tokens(roster_first)
    if not ads or not roster:
        return False
    for a, r in zip(ads, roster):
        if len(a) == 1 or len(r) == 1:
            if a[0] != r[0]:
                return False
        elif not a.startswith(r):   # startswith keeps your old prefix behaviour (e.g. Yuan -> Yuankun)
            return False
    return True


def is_uw_author(author, uw_authors):
    """`author` is an ADS-style 'Last, First Middle' string"""
    if author.count(",") != 1:
        return False
    last, first = author.split(", ")
    last = unidecode(last).lower()
    first = resolve_alias(last, first)
    return any(first_name_matches(first, option) for option in uw_authors.get(last, []))

def get_ads_papers(query, astronomy_collection=True, past_week=False, allowed_types=["article", "eprint"],
                   remove_known_papers=False, max_age_months=6):
    """Get papers from NASA/ADS based on a query

    Parameters
    ----------
    query : `str`
        Query used for ADS searchs
    astronomy_collection : `bool`, optional
        Whether to restrict to the astronomy collection, by default True
    past_week : `bool`, optional
        Whether to restrict to papers from the past week, by default False
    allowed_types : `list`, optional
        List of allowed types of papers, by default ["article", "eprint"]
    remove_known_papers : `bool`, optional
        Whether to drop papers already in data/papers.csv, by default False
    max_age_months : `int` or `None`, optional
        With past_week, drop papers whose publication month is more than this many months ago,
        by default 3. Set to None to keep every paper ADS returns.
    """
    # append astronomy collection to query if wanted
    if astronomy_collection:
        query += " collection:astronomy"

    # if in the past week
    if past_week:
        # use datetime to work out the dates
        today = datetime.date.today()
        week_ago = today - datetime.timedelta(weeks=4)

        # restrict the entdates to the date range of last week
        query += f" entdate:[{week_ago.strftime('%Y-%m-%d')} TO {today.strftime('%Y-%m-%d')}]"

    # get the papers
    papers = ads.SearchQuery(q=query, sort="date", fl=["abstract", "author", "citation_count", "doctype",
                                                       "first_author", "read_count", "title", "bibcode",
                                                       "pubdate", "keyword", 'pub'])

    papers_dict_list = []

    for paper in papers:
        if paper.doctype in allowed_types:
            year, month, _ = map(int, paper.pubdate.split("-"))
            month = max(month, 1)
            papers_dict_list.append({
                "link": f"https://ui.adsabs.harvard.edu/abs/{paper.bibcode}/abstract",
                "title": paper.title[0],
                "abstract": paper.abstract,
                "authors": paper.author,
                "date": datetime.date(year=year, month=month, day=1),
                "citations": paper.citation_count,
                "reads": paper.read_count,
                "keywords": paper.keyword,
                "publisher": paper.pub
            })
    # ADS's entdate is when a record was added or re-processed, so an old paper can show up as "new"
    # (e.g. when ADS ingests a back catalogue or merges records). Drop anything with an old pubdate.
    if past_week and max_age_months is not None:
        today = datetime.date.today()
        months = today.year * 12 + today.month - 1 - max_age_months
        cutoff = datetime.date(year=months // 12, month=months % 12 + 1, day=1)
        old_papers = [p for p in papers_dict_list if p["date"] < cutoff]
        for p in old_papers:
            print(f"Skipping old paper ({p['date']}): {p['title']}")
        papers_dict_list = [p for p in papers_dict_list if p["date"] >= cutoff]

    if remove_known_papers:
        papers_dict_list = filter_known_papers(papers_dict_list)
    return papers_dict_list


def check_uw_authors(paper, uw_authors):
    """Check if the authors of a paper are from UW

    Parameters
    ----------
    paper : `dict`
        Dictionary of paper information
    uw_authors : `dict`
        Dictionary of UW authors with last name as key and first initial as value

    Returns
    -------
    first_author : `bool`
        Whether the first author is from UW
    total_uw : `int`
        Total number of UW authors
    """
    first_author, total_uw = False, 0
    for i, author in enumerate(paper['authors']):
        if is_uw_author(author, uw_authors):
            if i==0:
                first_author = True
            total_uw += 1
    return first_author, total_uw


def filter_known_papers(papers_dict_list):
    papers = pd.read_csv("data/papers.csv")
    known_papers = [p.lower() for p in papers['title'].dropna().values]
    new_papers = []
    for paper in papers_dict_list:
        if paper['title'].lower() not in known_papers:
            new_papers.append(paper)
    return new_papers


def get_uw_authors():
    # read in the UW authors
    uw_authors_table = pd.read_csv("data/orcids.csv")
    uw_authors = defaultdict(list)
    for _, row in uw_authors_table.iterrows():
        uw_authors[row['last_name'].lower()].append(row['first_name'].lower())

    #alternate first name hack moved to aliases
    return uw_authors


def save_papers(papers_dict_list):
    """Save papers to a CSV file

    Parameters
    ----------
    papers_dict_list : `list`
        List of dictionaries of paper information
    """
    uw_authors = get_uw_authors()

    for i in range(len(papers_dict_list)):
        papers_dict_list[i]["first_author"] = papers_dict_list[i]["authors"][0]

    # create a dictionary of the data    
    df_dict = {key: [i[key] for i in papers_dict_list]
               for key in ['title','first_author','authors','date','publisher','keywords','link','abstract']}

    # initialize the first author and total UW authors
    uw_first_author = np.repeat(False, len(papers_dict_list))
    total_uw = np.zeros(len(papers_dict_list)).astype(int)

    # go through each paper and check UW authors
    for i, paper in enumerate(papers_dict_list):
        uw_first_author[i], total_uw[i] = check_uw_authors(paper, uw_authors)

    # add the first author and total UW authors to the dictionary
    df_dict['uw_first_author'] = uw_first_author
    df_dict['total_uw'] = total_uw

    # read in the current papers and add the new ones
    df = pd.read_csv("data/papers.csv")
    new_df = pd.DataFrame(df_dict)
    df = pd.concat([df,new_df])
    df.to_csv("data/papers.csv", index=False)


def bold_uw_authors(author_string, uw_authors=None):
    """Bold the uw authors in the list of authors

    Parameters
    ----------
    author_string : `str`
        Initial author string
    name : `str`
        Name of grad

    Returns
    -------
    authors: `str`
        Author string but with asterisks around the grad
    """
    authors = "_Authors: "

    if uw_authors is None:
        uw_authors = get_uw_authors()

    # go through each author in the list
    for author in author_string:
        if author.count(",") != 1:
            continue
        split_author = list(reversed(author.split(", ")))
        # add asterisks for bold in mrkdwn
        if is_uw_author(author, uw_authors):
            authors += f"*{' '.join(split_author)}*, "
        else:
            authors += f"{' '.join(split_author)}, "

    # add final underscore so the whole thing is italic
    authors = authors[:-2] + "_"
    return authors
