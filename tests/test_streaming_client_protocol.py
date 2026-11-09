import json
from unittest.mock import MagicMock, patch

import pytest

from backend_services.twitter_api_io_v2.streaming_client import (
    FILTER_RULE_BASE_URL,
    FILTER_RULE_MAX_CHARS,
    WEBSOCKET_URL,
    StreamingClient,
)


def _response(payload, status_code=200):
    response = MagicMock()
    response.status_code = status_code
    response.ok = 200 <= status_code < 300
    response.json.return_value = payload
    response.text = json.dumps(payload)
    return response


def test_websocket_uses_documented_url_without_query_string():
    websocket_app = MagicMock()
    with patch(
        'backend_services.twitter_api_io_v2.streaming_client.websocket.WebSocketApp',
        return_value=websocket_app,
    ) as app_factory:
        client = StreamingClient(api_key='key', query='#tornado')
        client._connect()

    assert app_factory.call_args.args[0] == WEBSOCKET_URL
    assert '?' not in app_factory.call_args.args[0]
    assert app_factory.call_args.kwargs['header'] == {'x-api-key': 'key'}
    websocket_app.run_forever.assert_called_once()


def test_filter_rule_is_registered_activated_and_deleted():
    add_response = _response({'status': 'success', 'rule_id': 'rule-123', 'msg': 'ok'})
    update_response = _response({'status': 'success', 'msg': 'ok'})
    delete_response = _response({'status': 'success', 'msg': 'ok'})

    client = StreamingClient(api_key='key', query='#tornado')
    with patch(
        'backend_services.twitter_api_io_v2.streaming_client.requests.request',
        side_effect=[add_response, update_response, delete_response],
    ) as request_mock:
        client._register_and_activate_rule()
        assert client._rule_id == 'rule-123'
        client._delete_rule()

    add_call, update_call, delete_call = request_mock.call_args_list
    assert add_call.args[:2] == ('POST', f'{FILTER_RULE_BASE_URL}/add_rule')
    assert add_call.kwargs['json']['value'] == '#tornado'
    assert update_call.args[:2] == ('POST', f'{FILTER_RULE_BASE_URL}/update_rule')
    assert update_call.kwargs['json']['rule_id'] == 'rule-123'
    assert update_call.kwargs['json']['is_effect'] == 1
    assert delete_call.args[:2] == ('DELETE', f'{FILTER_RULE_BASE_URL}/delete_rule')
    assert delete_call.kwargs['json'] == {'rule_id': 'rule-123'}
    assert client._rule_id is None


def test_filter_rule_permission_error_is_actionable():
    client = StreamingClient(api_key='key', query='#tornado')
    with patch(
        'backend_services.twitter_api_io_v2.streaming_client.requests.request',
        return_value=_response({'message': 'forbidden'}, status_code=403),
    ):
        with pytest.raises(RuntimeError, match='WebSocket/filter-rule permissions'):
            client._register_and_activate_rule()


def test_filter_rule_rejects_provider_query_length_before_network_call():
    client = StreamingClient(
        api_key='key',
        query='x' * (FILTER_RULE_MAX_CHARS + 1),
    )
    with patch(
        'backend_services.twitter_api_io_v2.streaming_client.requests.request'
    ) as request_mock:
        with pytest.raises(RuntimeError, match='255-character limit'):
            client._register_and_activate_rule()
    request_mock.assert_not_called()


def test_documented_batched_tweet_event_dispatches_every_tweet():
    received = []
    client = StreamingClient(
        api_key='key',
        query='#tornado',
        on_tweet=received.append,
    )
    client._on_message(
        MagicMock(),
        json.dumps({
            'event_type': 'tweet',
            'rule_id': 'rule-123',
            'rule_tag': 'tweetmapper_test',
            'tweets': [
                {
                    'id': '1',
                    'text': 'first',
                    'author': {'id': 'a1', 'username': 'one', 'name': 'One'},
                },
                {
                    'id': '2',
                    'text': 'second',
                    'author': {'id': 'a2', 'username': 'two', 'name': 'Two'},
                },
            ],
        }),
    )

    assert [tweet['id'] for tweet in received] == ['1', '2']
    assert client.tweet_count == 2
