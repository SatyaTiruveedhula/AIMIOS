from broker.kite_feed import KiteFeed


def test_connect_reapplies_cached_access_token(monkeypatch):
    feed = KiteFeed()
    feed.access_token = "cached-token"

    class FakeClient:
        def __init__(self, api_key):
            self.api_key = api_key
            self.access_token = None

        def set_access_token(self, access_token):
            self.access_token = access_token

    monkeypatch.setattr("broker.kite_feed.KiteConnect", FakeClient)

    feed.connect()

    assert feed.client.access_token == "cached-token"
