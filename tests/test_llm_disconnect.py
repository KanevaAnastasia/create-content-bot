from http.client import RemoteDisconnected
from unittest.mock import Mock

import pytest
from requests.exceptions import ConnectionError, ReadTimeout
from urllib3.exceptions import ProtocolError
from app import llm_utils


@pytest.mark.parametrize('error', [
    ConnectionError(ProtocolError('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))),
    ReadTimeout('read timeout'),
])
def test_requests_transport_failure_retries_and_allows_model_fallback(monkeypatch, error):
    submit = Mock(side_effect=[error, 'ok'])
    monkeypatch.setattr(llm_utils, 'submit_llm', submit)
    monkeypatch.setattr(llm_utils.time, 'sleep', lambda _: None)
    monkeypatch.setattr(llm_utils, 'LLM_TRANSPORT_MAX_ATTEMPTS', 2)
    assert llm_utils.safe_llm_call(lambda: 'unused', max_attempts=2) == 'ok'
    assert submit.call_count == 2
    assert llm_utils._is_retryable_with_other_key_or_model(error)


def test_transport_retries_are_bounded(monkeypatch):
    error = ConnectionError('Connection aborted.')
    submit = Mock(side_effect=error)
    monkeypatch.setattr(llm_utils, 'submit_llm', submit)
    monkeypatch.setattr(llm_utils.time, 'sleep', lambda _: None)
    monkeypatch.setattr(llm_utils, 'LLM_TRANSPORT_MAX_ATTEMPTS', 2)
    with pytest.raises(ConnectionError):
        llm_utils.safe_llm_call(lambda: None, max_attempts=5)
    assert submit.call_count == 2


@pytest.mark.parametrize('error', [ReadTimeout('read timeout'), ConnectionError('response lost')])
def test_openai_waits_up_to_1000_seconds_without_resubmitting(monkeypatch, error):
    monkeypatch.setenv('OPENAI_API_KEY', 'test-key')
    monkeypatch.setenv('TEXT_LLM_PROVIDER', 'openai')
    monkeypatch.setenv('GEMINI_GENERATE_TIMEOUT_SEC', '300')
    submit = Mock(side_effect=lambda fn, **kwargs: fn())
    monkeypatch.setattr(llm_utils, 'submit_llm', submit)
    monkeypatch.setattr(llm_utils.time, 'sleep', Mock())
    post = Mock(side_effect=error)
    monkeypatch.setattr(llm_utils.requests, 'post', post)

    with pytest.raises(type(error)):
        llm_utils.gemini_generate_sync('production prompts', model_profile='creative')

    post.assert_called_once()
    assert post.call_args.kwargs['timeout'] == (15, 1000)
    submit.assert_called_once()
    assert submit.call_args.kwargs['timeout_sec'] == 1030
    llm_utils.time.sleep.assert_not_called()


def test_storyboard_gemini_does_not_repeat_or_switch_model_on_transport_error(monkeypatch):
    monkeypatch.setenv('TEXT_LLM_PROVIDER', 'gemini')
    monkeypatch.setenv('GOOGLE_CLOUD_PROJECT', 'test')
    monkeypatch.setattr(llm_utils, 'selected_text_model', lambda: None)
    monkeypatch.setattr(llm_utils, '_load_vertex_generative_sdk', lambda: (None, None))
    monkeypatch.setattr(llm_utils, '_model_ids_for_profile', lambda _: ['first', 'second'])
    monkeypatch.setattr(llm_utils, 'get_vertex_safety_settings', lambda: [])
    monkeypatch.setattr(llm_utils, 'submit_llm', lambda fn: fn())
    monkeypatch.setattr(llm_utils.time, 'sleep', Mock())
    model = Mock()
    model.generate_content.side_effect = ReadTimeout('read timeout')
    get_model = Mock(return_value=model)
    monkeypatch.setattr(llm_utils, 'get_vertex_generative_model', get_model)

    with pytest.raises(ReadTimeout):
        llm_utils.gemini_generate_sync('storyboard', retry_transport=False)

    model.generate_content.assert_called_once()
    get_model.assert_called_once()
