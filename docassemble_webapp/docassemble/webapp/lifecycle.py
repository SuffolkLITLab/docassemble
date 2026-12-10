import re
import time
import redis
from flask import session, request, g, has_app_context
from flask_login import current_user
from sqlalchemy import event
from sqlalchemy.engine import Engine
from docassemble.base.functions import parse_accept_language
from docassemble.base.language.control import set_language
from docassemble.base.language.words import word
from docassemble.base.thread_context import empty_globals, global_context
from docassemble.webapp.config import DEFAULT_LANGUAGE, DEBUG, daconfig
from docassemble.webapp.interview.helpers import get_part


def queue_wait(elapsed):
    # nginx stamps each request with the time it passed it on, so the gap up to when Flask started is the wait in uWSGI's queue
    try:
        return max(0, time.time() - elapsed - float(request.environ.get('HTTP_X_REQUEST_START')))
    except (TypeError, ValueError):
        return None


def add_timing(name, started):
    # adds the time since 'started' to one stage of the Server-Timing header
    if has_app_context() and 'timings' in g:
        g.timings[name] = g.timings.get(name, 0) + time.perf_counter() - started


@event.listens_for(Engine, 'before_cursor_execute')
def start_query(conn, cursor, statement, parameters, context, executemany):
    conn.info['query_started'] = time.perf_counter()


@event.listens_for(Engine, 'after_cursor_execute')
def add_query_time(conn, cursor, statement, parameters, context, executemany):
    # adds up every query in the request into one 'db' time
    started = conn.info.get('query_started')
    if started is not None and has_app_context() and 'timings' in g:
        add_timing('db', started)
        g.query_count = g.get('query_count', 0) + 1


def time_redis(method):
    def wrapper(*args, **kwargs):
        started = time.perf_counter()
        try:
            return method(*args, **kwargs)
        finally:
            add_timing('redis', started)
    return wrapper


# every command goes through one of these two, so this covers all the redis clients
redis.Redis.execute_command = time_redis(redis.Redis.execute_command)
redis.client.Pipeline.execute = time_redis(redis.client.Pipeline.execute)


def init_app(app):
    @app.template_filter('word')
    def word_filter(text):
        return word(str(text))


    @app.context_processor
    def utility_processor():

        def user_designator(the_user):
            if the_user.email:
                return the_user.email
            return re.sub(r'.*\$', '', the_user.social_id)
        if 'language' in session:
            set_language(session['language'])
            lang = session['language']
        elif 'Accept-Language' in request.headers:
            langs = parse_accept_language(request.headers['Accept-Language'])
            if len(langs) > 0:
                set_language(langs[0])
                lang = langs[0]
            else:
                set_language(DEFAULT_LANGUAGE)
                lang = DEFAULT_LANGUAGE
        else:
            set_language(DEFAULT_LANGUAGE)
            lang = DEFAULT_LANGUAGE

        def in_debug():
            return DEBUG
        return {'word': word, 'in_debug': in_debug, 'user_designator': user_designator, 'get_part': get_part, 'current_language': lang, 'color_scheme': session.get('color_scheme', 0)}


    @app.before_request
    def start_timer():
        g.request_started = time.perf_counter()
        g.timings = {}


    @app.before_request
    def setup_variables():
        # reset_local_variables()
        global_object = empty_globals()
        g.global_context_token = global_context(global_object)
        g.global_context_token.__enter__()


    @app.teardown_request
    def teardown_variables(exc):
        token = getattr(g, 'global_context_token', None)
        if bool(token):
            token.__exit__(exc, exc, exc.__traceback__ if exc else None)


    @app.after_request
    def apply_security_headers(response):
        if request.endpoint is not None and request.endpoint.startswith('api_'):
            session.modified = False
        if app.config['SESSION_COOKIE_SECURE']:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        if 'embed' in g:
            return response
        response.headers["X-Content-Type-Options"] = 'nosniff'
        response.headers["X-XSS-Protection"] = '1'
        if daconfig.get('allow embedding', False) is not True:
            response.headers["X-Frame-Options"] = 'SAMEORIGIN'
            response.headers["Content-Security-Policy"] = "frame-ancestors 'self';"
        elif daconfig.get('cross site domains', []):
            response.headers["Content-Security-Policy"] = "frame-ancestors 'self' " + ' '.join(daconfig['cross site domains']) + ';'
        return response


    @app.after_request
    def add_server_timing(response):
        if 'request_started' in g:
            timings = {}
            elapsed = time.perf_counter() - g.request_started
            # everyone gets the total, the breakdown is for debug mode and admins
            if DEBUG or (current_user.is_authenticated and current_user.has_role('admin')):
                wait = queue_wait(elapsed)
                if wait is not None:
                    timings['queue'] = wait
                timings.update(g.timings)
            timings['total'] = elapsed
            entries = []
            for name, seconds in timings.items():
                entry = f'{name};dur={seconds * 1000:.1f}'
                if name == 'db':
                    entry += f';desc="queries: {g.query_count}"'
                entries.append(entry)
            response.headers['Server-Timing'] = ', '.join(entries)
        return response
