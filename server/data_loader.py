"""Read notebook outputs, falling back to the filtered business metadata."""
import bisect
import csv
import heapq
import json
from collections import defaultdict
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / 'data'
REVIEWS_PER_RESTAURANT = 10  # Index each restaurant's most recent reviews, so every restaurant has review text.


def json_lines(path):
    with path.open(encoding='utf-8') as source:
        for line in source:
            if line.strip():
                yield json.loads(line)


def keep_latest(latest, key, time, item):
    """Keep the REVIEWS_PER_RESTAURANT newest items per key; latest[key] is a min-heap by time."""
    heap = latest[key]
    if len(heap) < REVIEWS_PER_RESTAURANT:
        heapq.heappush(heap, (time, item))
    elif time > heap[0][0]:
        heapq.heapreplace(heap, (time, item))


def coordinate(value):
    return float(value) if value not in (None, '') else None


def load_data(data_dir=DATA_DIR):
    csv_path = data_dir / 'restaurants.csv'
    if csv_path.exists():
        with csv_path.open(encoding='utf-8', newline='') as source:
            businesses = list(csv.DictReader(source))
        metadata_source = csv_path.name
    else:
        path = data_dir / 'meta-SeattleArea.json'
        businesses = list(json_lines(path))
        metadata_source = path.name

    records = {}
    for business in businesses:
        if business.get('state') == 'Permanently closed':
            continue
        gid = business.get('gmap_id')
        if not gid or gid in records:
            continue
        categories = business.get('category') or []
        if isinstance(categories, str):
            categories = categories.split('|')
        records[gid] = {
            'id': gid, 'name': business.get('name') or 'Unnamed restaurant',
            'city': business.get('city') or None, 'address': business.get('address') or None,
            'category_primary': next(iter(categories), 'Restaurant'), 'categories': categories,
            'rating': float(business.get('avg_rating') or 0),
            'review_count': int(business.get('num_of_reviews') or 0),
            'latitude': coordinate(business.get('latitude')), 'longitude': coordinate(business.get('longitude')),
            'summary_text': '', 'matched_terms': [],
        }

    review_path = data_dir / 'reviews.parquet'
    json_path = data_dir / 'review-SeattleArea.json'
    reviews, review_source = [], None
    if review_path.exists():
        import pyarrow.parquet as pq
        # Pass 1: pick each restaurant's newest rows using only the small gmap_id and time columns.
        table = pq.read_table(review_path, columns=['gmap_id', 'time'])
        gids = table.column('gmap_id').to_pylist()
        times = table.column('time').cast('int64').to_pylist()
        del table
        latest = defaultdict(list)
        for row, (gid, time) in enumerate(zip(gids, times)):
            if gid in records:
                keep_latest(latest, gid, time, row)
        keep = sorted(row for heap in latest.values() for _, row in heap)
        # Pass 2: stream the text column and read only the chosen rows, so the full text never sits in memory.
        offset = 0
        for batch in pq.ParquetFile(review_path).iter_batches(batch_size=100_000, columns=['gmap_id', 'text']):
            start, end = bisect.bisect_left(keep, offset), bisect.bisect_left(keep, offset + batch.num_rows)
            if start < end:
                reviews += batch.take([row - offset for row in keep[start:end]]).to_pylist()
            offset += batch.num_rows
        review_source = review_path.name
    elif json_path.exists():
        seen = set()
        latest = defaultdict(list)
        for n, review in enumerate(json_lines(json_path)):
            text = review.get('text')
            key = (review.get('user_id'), review.get('gmap_id'), review.get('time'))
            if review.get('gmap_id') not in records or not isinstance(text, str) or not text.strip():
                continue
            if key in seen:
                continue
            seen.add(key)
            # n breaks ties between equal times so the heap never compares review dicts.
            keep_latest(latest, review['gmap_id'], review.get('time') or 0, (n, review))
        reviews = [review for heap in latest.values() for _, (_, review) in heap]
        review_source = json_path.name
    reviews = [r for r in reviews if r.get('gmap_id') in records and isinstance(r.get('text'), str) and r['text'].strip()]
    return records, reviews, {'metadata_source': metadata_source, 'review_source': review_source,
        'indexed_reviews': len(reviews), 'mode': 'reviews' if reviews else 'metadata'}
