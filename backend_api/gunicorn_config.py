"""Container lifecycle hooks; keep worker count at one for the stream broker."""
import signal

graceful_timeout=35


def post_worker_init(worker):
    from backend_api.services import streaming_lifecycle as lifecycle
    lifecycle.start_monitor()
    for signum in (signal.SIGTERM,signal.SIGINT,signal.SIGQUIT):
        previous=signal.getsignal(signum)
        def on_shutdown(received,frame,previous=previous):
            lifecycle.request_shutdown()
            if callable(previous):
                return previous(received,frame)
            worker.alive=False
        signal.signal(signum,on_shutdown)


def worker_exit(server,worker):
    from backend_api.services.streaming_lifecycle import shutdown_sessions
    shutdown_sessions(timeout=30)
