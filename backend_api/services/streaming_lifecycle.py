"""Start stream cleanup before Gunicorn waits for long-lived SSE responses."""
import logging
import os
import threading
import time

logger=logging.getLogger(__name__)
_requested=False
_requested_at=None
_lock=threading.Lock()
_threads=[]
_started=False
_monitor=None


def shutting_down():
    return _requested


def request_shutdown():
    # Signal handlers must not wait on locks or perform network/database I/O.
    global _requested,_requested_at
    if not _requested:
        _requested_at=time.monotonic()
        _requested=True


def shutdown_sessions(timeout=30):
    global _started
    request_shutdown()
    from backend_api.routes import streaming
    from backend_api.services.job_service import collection_start_lock
    with _lock:
        if not _started:
            _started=True
            with collection_start_lock,streaming._sessions_lock:
                sessions=list(streaming._sessions.items())
            def stop(key,session):
                try:
                    session.stop()
                    streaming._remove_session(key,expected=session)
                except Exception:
                    logger.exception('Stream shutdown failed; owned rule/raw evidence retained for recovery')
            for key,session in sessions:
                worker=threading.Thread(target=stop,args=(key,session),name='stream-shutdown',daemon=True)
                _threads.append(worker)
                worker.start()
    deadline=(_requested_at or time.monotonic())+max(0,timeout)
    for worker in list(_threads):
        worker.join(timeout=max(0,deadline-time.monotonic()))
    unfinished=sum(worker.is_alive() for worker in _threads)
    if unfinished:
        logger.error('Shutdown budget expired with %d stream finalizer(s); raw evidence and owned-rule recovery remain durable',unfinished)
    return {'unfinished':unfinished}


def start_monitor():
    global _monitor
    if _monitor is not None and _monitor.is_alive():
        return
    def monitor():
        last_recovery=0
        while not _requested:
            if time.monotonic()-last_recovery>=60:
                try:
                    from backend_api.services.stream_rule_service import recover
                    recover(os.getenv('TWITTERAPIIO_KEY',''))
                except Exception:
                    logger.exception('Owned streaming rule recovery needs maintainer review')
                last_recovery=time.monotonic()
            time.sleep(0.1)
        shutdown_sessions()
    _monitor=threading.Thread(target=monitor,name='stream-lifecycle',daemon=True)
    _monitor.start()
