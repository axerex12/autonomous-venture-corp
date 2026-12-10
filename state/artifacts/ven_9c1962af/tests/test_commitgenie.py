import pytest
from src.avc.commitgenie import CommitGenieClient

def test_client_init():
    client = CommitGenieClient(token='test')
    assert client.token == 'test'