import threading
from docassemble.base.error import DAException
from docassemble.base.interview_source import interview_source_from_string
from docassemble.base.parse import Interview

cache = {}
summary_cache = {}
_locks = {}
_locks_guard = threading.Lock()


def _lock_for(path):
    with _locks_guard:
        lock = _locks.get(path)
        if lock is None:
            lock = threading.RLock()
            _locks[path] = lock
        return lock


def get_interview(path):
    if path is None:
        raise DAException("Tried to load interview source with no path")
    if cache_valid(path):
        the_interview = cache[path]['interview']
        the_interview.from_cache = True
        return the_interview
    # one thread parses an interview, the others wait and reuse it
    with _lock_for(path):
        if cache_valid(path):
            the_interview = cache[path]['interview']
            the_interview.from_cache = True
            return the_interview
        interview_source = interview_source_from_string(path)
        interview_source.update()
        the_interview = Interview(source=interview_source)
        the_interview.from_cache = False
        cache[interview_source.path] = {'index': interview_source.get_index(), 'interview': the_interview, 'source': interview_source}
    return the_interview


def get_interview_summary(path):
    if cache_valid(path):
        return cache[path]['interview']
    if path in summary_cache and summary_cache[path]['index'] == summary_cache[path]['source'].get_index():
        return summary_cache[path]['interview']
    interview_source = interview_source_from_string(path)
    interview_source.update()
    the_interview = Interview(source=interview_source, metadata_only=True)
    summary_cache[interview_source.path] = {'index': interview_source.get_index(), 'interview': the_interview, 'source': interview_source}
    return the_interview


def clear_cache(path):
    if path in cache:
        del cache[path]
    if path in summary_cache:
        del summary_cache[path]


def cache_valid(question_path):
    if question_path in cache and cache[question_path]['index'] == cache[question_path]['source'].get_index():
        return True
    return False
