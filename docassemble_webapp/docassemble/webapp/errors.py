import hashlib
import json
import traceback
import re
import os
import tempfile
from jinja2.exceptions import TemplateError
from markupsafe import Markup
from flask_wtf.csrf import CSRFError
from bs4 import BeautifulSoup
import werkzeug.exceptions
from flask import (
    request,
    redirect,
    jsonify,
    render_template,
    flash,
    session,
    current_app,
)
from flask_login import current_user
from docassemble.base.error import (
    DANotFoundError,
    DAInvalidFilename,
    DAError,
    DASourceError,
)
from docassemble.base.functions import get_message_log, all_variables, interview_path
from docassemble.base.language.control import get_language
from docassemble.base.language.words import word
from docassemble.base.save_status import SS_NEW, SS_IGNORE
from docassemble.base.thread_context import this_thread
from docassemble.base.util import markdown_to_html
from docassemble.webapp.config import (
    ERROR_TYPES_NO_EMAIL,
    DEBUG,
    NOTIFICATION_CONTAINER,
    NOTIFICATION_MESSAGE,
    DEFER,
    DEFAULT_LANGUAGE,
    LOGFILE,
    daconfig,
)
from docassemble.webapp.daredis import r
from docassemble.webapp.interview.helpers import get_history, get_part
from docassemble.webapp.interview.views import index
from docassemble.webapp.lock import release_lock
from docassemble.webapp.mail.da_flask_mail import Message
from docassemble.webapp.mail.hooks import da_send_mail
from docassemble.webapp.translations import setup_translation
from docassemble.webapp.utils.helpers import noquote, get_requester_ip
from docassemble.webapp.utils.hooks import url_for
from docassemble.webapp.utils.logger import logmessage

def init_app(app):
    @app.errorhandler(404)
    def page_not_found_error(the_error):  # pylint: disable=unused-argument
        return render_template('pages/404.html'), 404


    @app.errorhandler(Exception)
    def server_error(the_error):
        setup_translation()
        if hasattr(the_error, 'interview') and hasattr(the_error, 'interview_status'):
            the_history = get_history(the_error.interview, the_error.interview_status)
        else:
            the_history = None
        if the_error.interview.debug:
            user_shown_history = the_history
        else:
            user_shown_history = None
        the_vars = None
        if isinstance(the_error, DASourceError):
            errmess = str(the_error)
            if (DEBUG and daconfig.get('development site is protected', False)) or (current_user.is_authenticated and current_user.has_role('admin', 'developer')):
                user_shown_errmess = str(the_error)
            else:
                user_shown_errmess = word("There was an error. Please contact the system administrator.")
            the_trace = None
            logmessage(str(the_error))
        elif isinstance(the_error, (DAError, DANotFoundError, DAInvalidFilename)):
            errmess = str(the_error)
            user_shown_errmess = errmess
            the_trace = None
            logmessage(errmess)
        elif isinstance(the_error, TemplateError):
            errmess = str(the_error)
            if hasattr(the_error, 'name') and the_error.name is not None:
                errmess += "\nName: " + str(the_error.name)
            if hasattr(the_error, 'filename') and the_error.filename is not None:
                errmess += "\nFilename: " + str(the_error.filename)
            if hasattr(the_error, 'docx_context'):
                errmess += "\n\nContext:\n" + "\n".join(map(lambda x: "  " + x, the_error.docx_context))
            the_trace = traceback.format_exc()
            user_shown_errmess = errmess
            try:
                logmessage(errmess)
            except:
                logmessage("Could not log the error message")
        else:
            try:
                errmess = str(type(the_error).__name__) + ": " + str(the_error)
            except:
                errmess = str(type(the_error).__name__)
            if hasattr(the_error, 'traceback'):
                the_trace = the_error.traceback
            else:
                the_trace = traceback.format_exc()
            if hasattr(this_thread, 'misc') and 'current_field' in this_thread.misc:
                errmess += "\nIn field index number " + str(this_thread.misc['current_field'])
            if hasattr(the_error, 'da_line_with_error'):
                errmess += "\nIn line: " + str(the_error.da_line_with_error)
            if hasattr(the_error, 'da_asking_question'):
                errmess += "\nNeeded by question: " + str(the_error.da_asking_question)
            user_shown_errmess = errmess
            try:
                logmessage(errmess)
            except:
                logmessage("Could not log the error message")
            logmessage(the_trace)
        if isinstance(the_error, DAError):
            error_code = the_error.error_code
        if isinstance(the_error, DANotFoundError):
            error_code = 404
        elif isinstance(the_error, werkzeug.exceptions.HTTPException):
            error_code = the_error.code
        else:
            error_code = 501
        if hasattr(the_error, 'user_dict'):
            the_vars = the_error.user_dict
        if hasattr(the_error, 'interview'):
            special_error_markdown = the_error.interview.consolidated_metadata.get('error help', None)
            if isinstance(special_error_markdown, dict):
                language = get_language()
                if language in special_error_markdown:
                    special_error_markdown = special_error_markdown[language]
                elif '*' in special_error_markdown:
                    special_error_markdown = special_error_markdown['*']
                elif DEFAULT_LANGUAGE in special_error_markdown:
                    special_error_markdown = special_error_markdown[DEFAULT_LANGUAGE]
                else:
                    special_error_markdown = None
        else:
            special_error_markdown = None
        if special_error_markdown is None:
            special_error_markdown = daconfig.get('error help', None)
        if special_error_markdown is not None:
            special_error_html = markdown_to_html(special_error_markdown)
        else:
            special_error_html = None
        flask_logtext = []
        if os.path.exists(LOGFILE):
            with open(LOGFILE, encoding='utf-8') as the_file:
                for line in the_file:
                    if re.match('Exception', line):
                        flask_logtext = []
                    flask_logtext.append(line)
        orig_user_shown_errmess = user_shown_errmess
        errmess = noquote(errmess)
        user_shown_errmess = noquote(user_shown_errmess)
        if re.search(r'\n', errmess):
            errmess = '<pre>' + errmess + '</pre>'
        else:
            errmess = '<blockquote class="blockquote">' + errmess + '</blockquote>'
        if re.search(r'\n', user_shown_errmess):
            user_shown_errmess = '<pre>' + user_shown_errmess + '</pre>'
        else:
            user_shown_errmess = '<blockquote class="blockquote">' + user_shown_errmess + '</blockquote>'
        initial_values = {
            "daMessageLog": get_message_log(),
            "daNotificationContainer": NOTIFICATION_CONTAINER % ('',),
            "daNotificationMessage": NOTIFICATION_MESSAGE,
        }
        script = f"""
    <script{DEFER} src="{url_for('static', filename="app/501.min.js")}"></script>
    <script{DEFER}>Object.assign(window, {json.dumps(initial_values)});</script>"""
        error_notification(the_error, message=errmess, history=the_history, trace=the_trace, the_request=request, the_vars=the_vars)
        if (request.path.endswith('/interview') or request.path.endswith('/start') or request.path.endswith('/run')) and interview_path() is not None:
            if this_thread.misc.get('save_status', SS_NEW) != SS_IGNORE:
                try:
                    release_lock(this_thread.current_info['session'], this_thread.current_info['yaml_filename'])
                except:
                    pass
            if 'in error' not in session and this_thread.interview is not None and 'error action' in this_thread.interview.consolidated_metadata:
                session['in error'] = True
                return index(action_argument={'action': this_thread.interview.consolidated_metadata['error action'], 'arguments': {'error_message': orig_user_shown_errmess, 'error_history': user_shown_history, 'error_trace': the_trace}}, refer=['error'])
        if int(int(error_code)/100) == 4:
            show_debug = False
        elif isinstance(the_error, (DAError, DAInvalidFilename)):
            show_debug = False
        elif DEBUG and daconfig.get('development site is protected', False):
            show_debug = True
        elif current_user.is_authenticated and current_user.has_role('admin', 'developer'):
            show_debug = True
        else:
            show_debug = False
        if error_code == 404:
            the_template = 'pages/404.html'
        else:
            the_template = 'pages/501.html'
        try:
            yaml_filename = interview_path()
        except:
            yaml_filename = None
        show_retry = request.path.endswith('/interview') or request.path.endswith('/start') or request.path.endswith('/run')
        extra_js = Markup(script)
        error_page_extra_js = get_part('error page extra javascript')
        if isinstance(error_page_extra_js, Markup):
            extra_js += error_page_extra_js
        return render_template(the_template, verbose=daconfig.get('verbose error messages', True), version_warning=None, error=user_shown_errmess, historytext=str(user_shown_history), logtext=str(the_trace), extra_js=extra_js, special_error=special_error_html, show_debug=show_debug, yaml_filename=yaml_filename, show_retry=show_retry), error_code


    @app.errorhandler(CSRFError)
    def handle_csrf_error(the_error):
        if request.method == 'POST' and '/checkout' not in request.url:
            setup_translation()
            if 'ajax' in request.form and int(request.form['ajax']):
                flash(word("Input not processed because the page expired."), "success")
                return jsonify({'action': 'reload', 'reason': 'csrf_error'})
            try:
                referer = str(request.referrer)
            except:
                referer = None
            if referer and referer != 'None':
                flash(word("Input not processed because the page expired."), "success")
                return redirect(referer)
        return server_error(the_error)


def error_notification(err, message=None, history=None, trace=None, referer=None, the_request=None, the_vars=None):
    recipient_email = daconfig.get('error notification email', None)
    if not recipient_email:
        return
    if err.__class__.__name__ in ['CSRFError', 'ClientDisconnected', 'MethodNotAllowed', 'DANotFoundError', 'DAInvalidFilename'] + ERROR_TYPES_NO_EMAIL:
        return
    email_recipients = []
    if isinstance(recipient_email, list):
        email_recipients.extend(recipient_email)
    else:
        email_recipients.append(recipient_email)
    if message is None:
        errmess = str(err)
    else:
        errmess = message
    try:
        email_address = current_user.email
    except:
        email_address = None
    session_id = None
    real_url = None
    temp_user_id = None
    request_id = None
    try:
        current_info = docassemble.base.functions.this_thread.current_info
        session_id = current_info.get('session')
        real_url = current_info.get('url')
        request_id = current_info.get('requestid')
        user_info_dict = current_info.get('user') or {}
        if str(user_info_dict.get('the_user_id', '')).startswith('t'):
            temp_user_id = user_info_dict.get('theid')
    except:
        pass
    if email_address is None and temp_user_id is not None:
        email_address = "temp user " + str(temp_user_id)

    if the_request:
        try:
            real_url = str(the_request.url)
        except:
            pass
        try:
            referer = str(the_request.referrer)
        except:
            referer = None
        try:
            ipaddress = get_requester_ip(the_request)
        except:
            ipaddress = None
    else:
        referer = None
        ipaddress = None
    if daconfig.get('error notification variables', DEBUG):
        if the_vars is None:
            try:
                the_vars = all_variables(include_internal=True)
            except:
                pass
    else:
        the_vars = None
    json_filename = None
    if the_vars is not None and len(the_vars):
        try:
            with tempfile.NamedTemporaryFile(mode='w', prefix="datemp", suffix='.json', delete=False, encoding='utf-8') as fp:
                fp.write(json.dumps(the_vars, sort_keys=True, indent=2))
                json_filename = fp.name
        except:
            pass
    the_interview_path = interview_path()
    lines = str(errmess).strip().splitlines()
    headline = lines[0][:80] if lines else ''
    same_error = err.__class__.__name__ + '|' + str(the_interview_path) + '|' + re.sub(r'\d+', '', headline)
    fingerprint = hashlib.sha1(same_error.encode('utf-8', 'replace')).hexdigest()[:10]
    logmessage('app_event: level=error class=%s interview=%s fingerprint=%s request_id=%s' % (
        err.__class__.__name__, str(the_interview_path).replace(' ', '_'), fingerprint, request_id))
    skipped = 0
    try:
        the_key = 'da:errornotification:' + fingerprint
        if not r.set(the_key, 1, nx=True, ex=60):
            r.incr(the_key + ':skipped')
            r.expire(the_key + ':skipped', 3600)
            return
        skipped = int(r.get(the_key + ':skipped') or 0)
        r.delete(the_key + ':skipped')
    except Exception as ex:
        logmessage('error_notification throttle failed: ' + repr(ex))
    try:
        try:
            subject = current_app.config['APP_NAME'] + " error: " + err.__class__.__name__
            if headline:
                subject += " - " + headline
            html = "<html>\n  <body>\n    <p>There was an error in the " + current_app.config['APP_NAME'] + " current_application.</p>\n    <p>The error message was:</p>\n<pre>" + err.__class__.__name__ + ": " + str(errmess) + "</pre>\n"
            body = "There was an error in the " + current_app.config['APP_NAME'] + " application.\n\nThe error message was:\n\n" + err.__class__.__name__ + ": " + str(errmess)
            if skipped:
                body += "\n\nEmails skipped since the last one: " + str(skipped)
                html += "<p>Emails skipped since the last one: " + str(skipped) + "</p>"
            if trace is not None:
                body += "\n\n" + str(trace)
                html += "<pre>" + str(trace) + "</pre>"
            if history is not None:
                body += "\n\n" + BeautifulSoup(history, "html.parser").get_text('\n')
                html += history
            if session_id is not None:
                body += "\n\nThe session ID was " + str(session_id)
                html += "<p>The session ID was " + str(session_id) + "</p>"
            if request_id is not None:
                body += "\n\nThe request ID was " + str(request_id)
                html += "<p>The request ID was " + str(request_id) + "</p>"
            if real_url is not None:
                body += "\n\nThe URL was " + str(real_url)
                html += "<p>The URL was " + str(real_url) + "</p>"
            if referer is not None and referer != 'None':
                body += "\n\nThe referer URL was " + str(referer)
                html += "<p>The referer URL was " + str(referer) + "</p>"
            elif the_interview_path is not None:
                body += "\n\nThe interview was " + str(the_interview_path)
                html += "<p>The interview was " + str(the_interview_path) + "</p>"
            if email_address is not None:
                body += "\n\nThe user was " + str(email_address)
                html += "<p>The user was " + str(email_address) + "</p>"
            if 'external hostname' in daconfig and daconfig['external hostname'] is not None:
                body += "\n\nThe external hostname was " + str(daconfig['external hostname'])
                html += "<p>The external hostname was " + str(daconfig['external hostname']) + "</p>"
            html += "\n  </body>\n</html>"
            msg = Message(subject, recipients=email_recipients, body=body, html=html)
            if json_filename:
                with open(json_filename, 'rb') as fp:
                    msg.attach('variables.json', 'application/json', fp.read())
            da_send_mail(msg, None)
        except BaseException as zerr:
            logmessage(str(zerr))
            body = "There was an error in the " + current_app.config['APP_NAME'] + " application."
            html = "<html>\n  <body>\n    <p>There was an error in the " + current_app.config['APP_NAME'] + " application.</p>\n  </body>\n</html>"
            msg = Message(subject, recipients=email_recipients, body=body, html=html)
            if json_filename:
                with open(json_filename, 'rb') as fp:
                    msg.attach('variables.json', 'application/json', fp.read())
            da_send_mail(msg, None)
    except Exception as ex:
        logmessage('error_notification failed: ' + repr(ex))
