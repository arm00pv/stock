import threading
import traceback

from database import finish_job_run, start_job_run

_active_jobs = {}
_lock = threading.Lock()


def is_job_running(job_name):
    with _lock:
        thread = _active_jobs.get(job_name)
        return bool(thread and thread.is_alive())


def get_active_job_names():
    with _lock:
        return [name for name, t in _active_jobs.items() if t.is_alive()]


def launch_background_job(job_name, target_fn, *args, **kwargs):
    """
    Runs a maintenance/pipeline job in a background daemon thread so Flask HTTP
    endpoints return immediately without Gunicorn/Apache timeouts.
    Prevents duplicate concurrent executions of the same job_name.
    """
    with _lock:
        existing = _active_jobs.get(job_name)
        if existing and existing.is_alive():
            return {'started': False, 'message': f"Job '{job_name}' is already running."}

        job_id = start_job_run(job_name)

        def _runner():
            try:
                result = target_fn(*args, **kwargs)
                summary = str(result) if result else f"Job '{job_name}' completed."
                finish_job_run(job_id, 'completed', summary=summary[:250])
            except Exception as exc:
                tb = traceback.format_exc()
                print(f"Background job '{job_name}' failed: {exc}\n{tb}")
                finish_job_run(job_id, 'failed', summary=str(exc)[:250], details=tb[:2000])
            finally:
                with _lock:
                    _active_jobs.pop(job_name, None)

        thread = threading.Thread(target=_runner, name=f"job-{job_name}", daemon=True)
        _active_jobs[job_name] = thread
        thread.start()

    return {'started': True, 'job_id': job_id, 'message': f"Job '{job_name}' started in background."}
