from locust.env import Environment

from unittest.mock import patch

import pytest


def test_qdrant_search_reports_errors_to_its_environment():
    pytest.importorskip("qdrant_client")
    from locust.contrib.qdrant import QdrantUser

    class SearchUser(QdrantUser):
        collection_name = "documents"

    environment = Environment()
    requests = []
    environment.events.request.add_listener(lambda **kwargs: requests.append(kwargs))
    error = RuntimeError("query failed")
    with patch("locust.contrib.qdrant.QdrantClient") as client:
        client.return_value.query_points.side_effect = error
        SearchUser(environment).search([1.0, 0.0])

    assert [(r["request_type"], r["name"], r["exception"]) for r in requests] == [("qdrant", "search", error)]


def test_milvus_search_and_recall_use_the_same_environment():
    pytest.importorskip("pymilvus")
    from locust.contrib.milvus import MilvusUser

    environment = Environment()
    requests = []
    environment.events.request.add_listener(lambda **kwargs: requests.append(kwargs))
    with patch("locust.contrib.milvus.MilvusV2Client") as client:
        client.return_value.search.return_value = {"response_time": 12, "recall": 0.75, "retrieved_count": 4}
        MilvusUser(environment).search([[1.0, 0.0]], "embedding", 4, calculate_recall=True)

    assert [(r["request_type"], r["name"], r["response_time"]) for r in requests] == [
        ("milvus", "search", 12),
        ("milvus", "recall", 75),
    ]
