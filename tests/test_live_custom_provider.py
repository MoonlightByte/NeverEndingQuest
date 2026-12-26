"""Real provider subprocess/SDK regressions, isolated from operator settings.

The fake HTTP transport speaks SSE/JSON; socket connections are forbidden. No
credentials, keyring contents or live game files are read. Both the parent and
its real provider child run from a temporary copy of the public Python sources.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest

ROOT = Path(os.environ.get("NEQ_PROVIDER_TEST_ROOT", Path(__file__).resolve().parents[1]))
# The parallel case's handler waits up to OVERLAP_SECONDS for the other provider
# child; the worker timeout leaves 30 s beyond that for start-up on a loaded machine.
OVERLAP_SECONDS = 60
WORKER_TIMEOUT = OVERLAP_SECONDS + 30


def _run_fixture_worker(command, *, cwd, env, timeout=WORKER_TIMEOUT):
    """Contain this fixture's descendants, including on timeout/Ctrl-C.

    subprocess.run(timeout=...) only kills the direct worker. Its provider
    child can survive and retain the captured pipes. Never search for or kill
    unrelated Python processes: the group/tree here belongs to this Popen.
    """
    process = subprocess.Popen(
        command, cwd=cwd, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, start_new_session=os.name == 'posix',
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    finally:
        if os.name == 'posix':
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            # Also covers an exited worker with a surviving provider child.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif process.poll() is None:
            # The root is still our owned Popen; /T includes its descendants.
            try:
                subprocess.run(
                    ['taskkill', '/PID', str(process.pid), '/T', '/F'],
                    capture_output=True, timeout=5, check=False,
                )
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        for pipe in (process.stdout, process.stderr):
            pipe.close()


@pytest.fixture(scope='session')
def installed_openai_sdk(tmp_path_factory):
    """Stage the installed SDK unchanged, outside the per-case deadline.

    OpenAI 3.x imports over a thousand small files. On WSL /mnt/c, parent +
    fresh-child imports alone can exceed 25 seconds. A session-local copy on
    pytest's temp filesystem removes that I/O assumption without extending
    deadlines, changing SDK versions or bypassing real child/SDK execution.
    """
    spec = importlib.util.find_spec('openai')
    assert spec and spec.submodule_search_locations, 'Install the OpenAI SDK to run these tests'
    destination = tmp_path_factory.mktemp('installed-openai-sdk')
    for package in ('openai', 'idna', 'sniffio', 'filelock', 'jsonschema',
                    'jsonschema_specifications', 'referencing', 'rpds', 'attrs', 'attr', 'annotated_types', 'typing_inspection', 'exceptiongroup'):
        installed = spec if package == 'openai' else importlib.util.find_spec(package)
        if installed and installed.submodule_search_locations:
            shutil.copytree(
                next(iter(installed.submodule_search_locations)), destination / package,
                ignore=shutil.ignore_patterns('__pycache__', '*.pyc'),
            )
    # Only the HTTP stub and SDK belong on PYTHONPATH. Putting the copied
    # project there hides broken by-path imports in the child (#2514).
    (destination / 'sitecustomize.py').write_text(SITE_CUSTOMIZE)
    return destination

SITE_CUSTOMIZE = r'''
import importlib.util, json, socket
from pathlib import Path

def forbidden(*a, **k):
    raise AssertionError("External networking forbidden in provider fixture")
socket.socket.connect = forbidden
socket.create_connection = forbidden
import httpx

project_visible = importlib.util.find_spec('core') is not None

def handler(request):
    body = json.loads(request.content)
    plan = json.loads(Path("http-plan.json").read_text())
    auth = request.headers.get("Authorization") or request.headers.get("x-goog-api-key")
    record = {"project_visible_at_start":project_visible, "url": str(request.url), "body": body,
              "auth_matches": auth in ("Bearer fixture-token", "fixture-token"),
              "environment": __import__('os').environ.get('FIXTURE_API_KEY'),
              "call_site": request.headers.get("X-NEQ-Call-Site"),
              "pid": __import__('os').getpid()}
    # One file per request: concurrent appends to a shared file can lose a record on Windows.
    Path("http-requests").mkdir(exist_ok=True)
    calls = 0
    while True:
        calls += 1
        try:
            with Path("http-requests", "%d.json" % calls).open("x") as f:
                f.write(json.dumps(record))
            break
        except FileExistsError:
            pass
    if plan.get('overlap'):
        import time, os
        Path('overlap').mkdir(exist_ok=True)
        Path('overlap',str(os.getpid())).touch()
        deadline=time.monotonic()+plan['overlap']
        while len(list(Path('overlap').iterdir()))<plan.get('together',2) and time.monotonic()<deadline:
            time.sleep(0.01)
        assert len(list(Path('overlap').iterdir()))==plan.get('together',2), 'Provider calls were serialized'
    if plan.get("slow_teardown"):
        import atexit
        atexit.register(lambda: (__import__("time").sleep(2), Path("teardown-ran").touch()))
    if plan.get("block"):
        import time
        time.sleep(30)
    asked = json.dumps(body)
    if plan.get("count_running"):
        import time
        running = Path("running"); running.mkdir(exist_ok=True)
        mine = running / str(record["pid"]); mine.touch()
        time.sleep(0.5)
        record["running"] = len(list(running.iterdir()))
        Path("http-requests", "%d.json" % calls).write_text(json.dumps(record))
        mine.unlink()
    if plan.get("alive") and plan["alive"] in asked:
        # It keeps sending signs of life and never answers.
        def endless():
            import time
            yield b'data: {"type":"response.created","response":{"id":"fixture-endless","object":"response","status":"in_progress","model":"fixture","output":[]}}\n\n'
            for _ in range(300):
                time.sleep(0.1)
                yield b'data: {"type":"response.in_progress","response":{"id":"fixture-endless","object":"response","status":"in_progress","model":"fixture","output":[]}}\n\n'
        return httpx.Response(200,headers={"Content-Type":"text/event-stream"},content=endless())
    if plan.get("quiet") and calls <= plan["quiet"]:
        # It takes the request up and then says nothing more.
        def silent():
            yield b'data: {"type":"response.created","response":{"id":"fixture-silent","object":"response","status":"in_progress","model":"fixture","output":[]}}\n\n'
            __import__("time").sleep(20)
        return httpx.Response(200,headers={"Content-Type":"text/event-stream"},content=silent())
    if request.url.host == "unavailable.invalid":
        raise httpx.ConnectError("Fixture connection unavailable", request=request)
    if plan.get('require_key') and not record['auth_matches']:
        return httpx.Response(401,json={'error':{'message':'Fixture credential unavailable','type':'authentication_error'}})
    status = plan.get("statuses", [200])[min(calls-1, len(plan.get("statuses", [200]))-1)]
    if status == 307:
        return httpx.Response(307, headers={"location": "/fixture-redirect"})
    if status != 200:
        error = {"message": "Fixture rejected request", "type": "fixture_error"}
        if plan.get("error_code"):
            error["code"] = plan["error_code"]
        return httpx.Response(status, json={"error": error})
    if plan.get("delay_first") and calls == 1:
        __import__("time").sleep(plan["delay_first"])
    text = plan.get("content", '{"ok":true}')
    if plan.get("own_answer"):
        text = json.dumps({"asked": next(mark for mark in plan["own_answer"] if mark in asked)})
    if "generateContent" in request.url.path:
        return httpx.Response(200, json={"candidates":[{"content":{"parts":[{"text":text}],"role":"model"},"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":4,"candidatesTokenCount":3,"totalTokenCount":7}})
    if request.url.path.endswith("/responses"):
        response = {"id":"fixture-response-"+str(__import__("os").getpid()), "object":"response", "status":"completed", "model":body["model"], "output":[],"usage":{"input_tokens":4,"output_tokens":3,"total_tokens":7}}
        events = [dict(type="response.created", response=dict(response,status="in_progress")),dict(type="response.output_text.delta",delta=text,output_index=0,content_index=0,item_id="fixture-message"),dict(type="response.completed",response=response)]
        if plan.get("finish") == "length":
            events[-1] = dict(type="response.incomplete", response=dict(
                response, status="incomplete", incomplete_details={"reason": "max_output_tokens"}))
        elif plan.get("cut_short") and calls <= plan["cut_short"]:
            events = events[:1]
        elif plan.get("finish") == "refused":
            events.insert(-1, dict(type="response.refusal.delta", delta="Fixture refusal",
                                   output_index=0, content_index=0, item_id="fixture-message"))
        content = ''.join('data: '+json.dumps(event)+'\n\n' for event in events)
    else:
        chunk = {"id":"fixture-response-"+str(__import__("os").getpid()), "object":"chat.completion.chunk", "model":body["model"],"choices":[{"index":0,"delta":{"content":text},"finish_reason":"stop"}],"usage":{"prompt_tokens":4,"completion_tokens":3,"total_tokens":7}}
        content = 'data: '+json.dumps(chunk)+'\n\ndata: [DONE]\n\n'
    return httpx.Response(200,headers={"Content-Type":"text/event-stream"},content=content.encode())
httpx.HTTPTransport = lambda *a, **k: httpx.MockTransport(handler)
_original_client_init = httpx.Client.__init__
def mock_client_init(self, *a, **k):
    k['transport'] = httpx.MockTransport(handler)
    k['trust_env'] = False
    _original_client_init(self, *a, **k)
httpx.Client.__init__ = mock_client_init
'''

WORKER = r'''
import copy, json, os, sys, threading, time
from pathlib import Path
import model_config
from core.ai import api_client
from utils.capture import multi_model_capture as capture, live_provider_call as live, waiting_child
from utils import openai_usage_tracker as usage
scenario=json.loads(Path('scenario.json').read_text())
statuses=[];envelopes=[];children=[]
scope=live.LiveTurnScope()
if scenario.get('parent_credential'):
    model_config.get_secret=lambda name:'fixture-token' if name=='local_api_key' else None
# Short polling in tests only; cancellation and authority logic remain real.
live._HEARTBEAT_SECONDS=0.02
original_log=live._log_generation
original_popen=live.subprocess.Popen
original_wait=live._interruptible_wait

def log_generation(task,messages,envelope,started):
    envelopes.append(copy.deepcopy(envelope))
    original_log(task,messages,envelope,started)
    if len(envelopes)>=3:
        scope.request_supersession('reset')  # Bound a broken baseline, not production retry policy.
live._log_generation=log_generation

def spawn(*a,**k):
    if not a or not isinstance(a[0], (list,tuple)) or '--provider-child' not in a[0]:
        return original_popen(*a,**k)
    assert 'fixture-token' not in repr(a) + repr(k), 'Credential escaped stdin transport'
    if scenario.get('change_settings') and not children:
        Path('user_settings.json').write_text(json.dumps({'model_provider':'openai','local_base_url':'https://unavailable.invalid/v1','local_model':'wrong/model','local_api_key':'wrong-fixture-token'}))
        model_config.set_provider('openai')
    from utils import provider_gateway
    command=provider_gateway.child_argv([sys.executable, str(Path(live.__file__).resolve()), '--provider-child'])
    if '--load-ahead' in a[0]:
        # Started for the next call: it counts as a child only when a call takes it.
        assert list(a[0]) == command+['--load-ahead', a[0][-1]]
        assert 'FIXTURE_API_KEY' in os.environ and 'FIXTURE_API_KEY' not in k['env']
        p=original_popen(*a,**k);ahead.append(p)
        return p
    assert list(a[0]) == command
    p=original_popen(*a,**k);children.append(p)
    return p
live.subprocess.Popen=spawn
ahead=[]
os.environ['FIXTURE_API_KEY']='held-back-until-the-request'
def take(provider):
    child=original_take(provider)
    if child is not None:
        children.append(child.process)
    return child
original_take=waiting_child.take
waiting_child.take=take
live._interruptible_wait=lambda seconds,*a,**k:original_wait(min(seconds,0.02),*a,**k)
requested=lambda:Path('http-requests').is_dir() and any(Path('http-requests').iterdir())
if scenario.get('authority')=='before':
    authority=lambda:False
elif scenario.get('authority')=='after':
    authority=lambda:not requested()
else:
    authority=lambda:True

def cancel():
    deadline=time.monotonic()+10
    while not requested() and time.monotonic()<deadline:time.sleep(0.01)
    scope.request_supersession('reset')
if scenario.get('cancel'):
    threading.Thread(target=cancel,daemon=True).start()
if scenario.get('retry_change'):
    original_log2=live._log_generation
    def log_and_change(*a):
        original_log2(*a)
        if len(envelopes)==1:
            Path('user_settings.json').write_text(json.dumps({'model_provider':'openai','local_base_url':'https://unavailable.invalid/v1','local_model':'wrong/model','local_api_key':'wrong-fixture-token'}))
            model_config.set_provider('openai')
    live._log_generation=log_and_change
if scenario.get('capture'):
    capture._config={'capture_enabled':True,'full_tier_variants':[], 'mini_tier_variants':[]}
    os.environ['NEQ_MULTI_MODEL_CAPTURE']='1'
    os.environ['NEQ_MODEL_CAPTURE_DIR']=str(Path('model_captures').resolve())
if scenario.get('cancel_after_response'):
    original_reconstruct=live._reconstruct_response
    def reconstruct_and_cancel(envelope):
        response=original_reconstruct(envelope)
        scope.request_supersession('reset')
        return response
    live._reconstruct_response=reconstruct_and_cancel
usage._global_tracker=usage.OpenAIUsageTracker(telemetry_log='fixture-usage.jsonl')
def ahead_case(change):
    """Two calls with one child waiting between them, and what became of it."""
    from utils import secret_store
    def one_call():
        return live.call_live_provider('T067',[{'role':'user','content':'Fixture'}],
            dict(model='fixture-model',_request_provider='openai',task_id='T067'),status_emit=statuses.append)
    def loaded():
        deadline=time.monotonic()+20
        while not waiting_child._waiting.reader.ready and time.monotonic()<deadline:time.sleep(0.01)
        assert waiting_child._waiting.reader.ready
    if change=='off':
        waiting_child.IDLE_SECONDS=0
    if change=='idle':
        waiting_child.IDLE_SECONDS=0.01
    memory={'free':waiting_child.START_FREE_MB}
    waiting_child.free_mb=lambda:memory['free']
    waiting_child.CHECK_SECONDS=0.05
    if change=='little_memory':
        memory['free']-=1
    elif change=='unknown_memory':
        memory['free']=None
    one_call()
    if change in ('off','little_memory','unknown_memory'):
        assert not ahead
    elif change=='idle':
        ahead[0].wait(timeout=20)
    elif change=='memory_runs_short':
        loaded()
        memory['free']=waiting_child.KEEP_FREE_MB
        time.sleep(0.5)
        assert ahead[0].poll() is None, 'It ended with enough memory left'
        memory['free']-=1
        ahead[0].wait(timeout=20)
    else:
        loaded()
        assert not waiting_child._waiting.reader.phases, 'It started work without a request'
    if change=='settings':
        model_config._save_user_settings(dict(model_config._load_user_settings(),local_model='another/model'))
    elif change=='provider':
        model_config.set_provider('gemini')
    elif change=='key':
        secret_store.set_secret('openai_api_key','fixture-other')
    elif change=='forgotten_key':
        secret_store.delete_secret('openai_api_key')
    elif change=='dies':
        counted_take=waiting_child.take
        def take_dead(provider):
            child=counted_take(provider)
            if child is not None:
                child.process.kill();child.process.wait()
            return child
        waiting_child.take=take_dead
    dropped=bool(ahead) and ahead[0].poll() is not None
    waiting_child.IDLE_SECONDS=0
    answer=one_call()
    return {'kind':'success','content':answer.choices[0].message.content,'dropped':dropped,
            'same_child':bool(ahead) and children[1] is ahead[0]}

result={}
try:
    with usage.module_build_usage_scope('fixture-startup'):
        if scenario.get('ahead'):
            result=ahead_case(scenario['ahead'])
        elif scenario.get('creator'):
            from core.generators import module_declaration as declaration, module_generator as generator
            context=usage.get_module_build_usage_context()
            context.connection.armed=True
            case=scenario['creator']
            if case=='latched':
                context.connection.record_failure('bad_key','openai',reissued=False)
            area=Path('modules/Fixture/areas/A.json')
            row={'name':'Aster','description':'Holds the gate.','attitude':'friendly','private':'NPC_SENTINEL'}
            scene={'locationId':'A01','name':'Gate','npcs':[row],'description':'Gate notes.',
                   'private':'SCENE_SENTINEL'}
            if case=='no-candidates':
                scene['npcs']=[]
            area.write_text(json.dumps({'areaId':'A','locations':[scene]}))
            area.with_name('A_BU.json').write_bytes(area.read_bytes())
            area.parents[1].joinpath('module_plot.json').write_text(json.dumps({
                'plotTitle':'Gate work','plotPoints':[{'id':'PP001','description':'Open the gate.',
                'private':'PLOT_SENTINEL'}], 'unrelated':'METADATA_SENTINEL'}))
            Path('party_tracker.json').write_text('{"private":"TRACKER_SENTINEL"}')
            Path('journal.json').write_text('{"private":"JOURNAL_SENTINEL"}')
            if case=='literal':
                declaration.CREATOR_IN_SERVICE_PROMPT += '\n'
            if case=='reserve':
                scope.claim_provider_generation_detail=lambda reserve=0: 'ceiling' if reserve else 'ok'
            measured={}
            if case=='oversize':
                send=declaration.creator_casting_check
                def measure(packet):
                    messages=[{'role':'system','content':declaration.CREATOR_IN_SERVICE_PROMPT},
                              {'role':'user','content':json.dumps(packet,ensure_ascii=False,separators=(',',':'))}]
                    return len(json.dumps(messages,ensure_ascii=False,separators=(',',':')).encode('utf-8'))
                def over_limit(packet,binding):
                    scene=packet['people'][0]['scene']
                    remaining=131073-measure(packet)
                    scene['description']+='\u00e9'*(remaining//2)+'x'*(remaining%2)
                    measured['request_size']=measure(packet)
                    return send(packet,binding)
                declaration.creator_casting_check=over_limit
            if case in {'late','admission'}:
                transport=live.call_live_provider
                def shortened(*args, **kwargs):
                    if 'creator_deadline' in kwargs:
                        kwargs['creator_deadline']=time.monotonic()+(2.0 if case=='late' else 0.05)
                    return transport(*args, **kwargs)
                live.call_live_provider=shortened
                if case=='admission':
                    admit=live.begin_build_attempt
                    def slow_admission(*args):
                        time.sleep(.10)
                        return admit(*args)
                    live.begin_build_attempt=slow_admission
            casting=generator.CreatorCasting()
            try:
                candidate=Path('modules/Keep_of_Doom') if case=='shipped' else area.parents[1]
                casting.choose(candidate, (scope,statuses.append), ())
                result={'kind':'creator','status':casting.status,'selected':list(casting.selected),
                        'stop':context.connection.stopped_class}
                result.update(measured)
                if scenario.get('after'):
                    result['ordinary']=declaration._t122_call('Ordinary T122 fixture')
            except Exception as exc:
                result={'kind':type(exc).__name__, 'stop':context.connection.stopped_class}
        elif scenario.get('ordinary_probe'):
            from core.generators.module_declaration import _t122_call
            result={'kind':'ordinary','ordinary':_t122_call('Ordinary T122 fixture')}
        elif scenario.get('side_by_side'):
            from core.generators import module_declaration as declaration
            context=usage.get_module_build_usage_context()
            context.connection.armed=True
            declaration.SIDE_BY_SIDE_BEAT_SECONDS=0.3
            if scenario.get('limit'):
                live._WHOLE_CALL_SECONDS['T134']=scenario['limit']
            if scenario.get('optional_total'):
                live._OPTIONAL_LADDER_TOTAL_SECONDS=scenario['optional_total']
            if scenario.get('stop_hook'):
                # As the toolkit's Cancel button sets it.
                from core.nql.apply import engine_stop_check
                def pressed():
                    if requested():
                        raise RuntimeError('Cancel pressed')
                engine_stop_check.set(pressed)
            if scenario.get('player_turn'):
                # A background build: the player's turn goes first.
                live.begin_build_attempt=lambda *a:(time.sleep(scenario['player_turn']),object())[1]
                live.end_build_attempt=lambda *a,**k:None
            beats=[]
            def on_beat(done,every):
                beats.append([done,every])
                if scenario.get('cancel_pressed') and requested():
                    raise RuntimeError('Cancel pressed')
            started=time.monotonic()
            try:
                result={'kind':'success','answers':declaration.side_by_side('T134','fixture_deeds',
                    [({'type':'object'},prompt) for prompt in scenario['side_by_side']],scope,on_beat)}
            except (RuntimeError,live.LiveProviderSuperseded) as exc:
                result={'kind':type(exc).__name__,'error':str(exc)}
            result.update(beats=beats,seconds=time.monotonic()-started,sends=scope.provider_generations,
                          stop=context.connection.stopped_class)
        elif scenario.get('along'):
            from core.ai import who_comes_along
            from utils import provider_gateway
            if scenario.get('gateway'):
                provider_gateway._gateway='https://gateway.invalid/v1'
            turn=live.open_live_turn_scope()
            people=[('occ:Three_Cold_Forges/V02/oda','Reeve Oda Brack'),('occ:Three_Cold_Forges/V02/tarn','Tarn Hollis')]
            ask=lambda words:who_comes_along.ask(turn,scenario['provider'],'Deepvein Smithy','Stonebrow Smithy',people,words)
            started=time.monotonic()
            question=ask(scenario['along'])
            if not scenario.get('review_is_over'):
                question._ended.wait(30)
            answers=question.answer()
            result={'kind':'success','answers':answers,'seconds':time.monotonic()-started,'once':ask(scenario['along']) is question}
            question._ended.wait(30)
            result.update(sends=turn.provider_generations,statuses_of_the_turn=list(statuses))
            live.close_live_turn_scope(turn)
        elif scenario.get('side_work'):
            # Beside the game, in a thread of its own: no build, and no player's turn.
            from core.generators import module_declaration as declaration
            result, work = {}, live.SideWorkScope()
            def beside():
                try:
                    with live.bind_side_work(work):
                        result.update(kind='success', answers=declaration.side_by_side('T134', 'fixture_places',
                            [({'type':'object'}, prompt) for prompt in scenario['side_work']], work))
                except BaseException as exc:
                    result['kind']=type(exc).__name__
            turn=live.open_live_turn_scope()
            started=time.monotonic()
            thread=threading.Thread(target=beside, daemon=True); thread.start()
            while not requested():
                time.sleep(0.05)
            if scenario['meanwhile'] == 'turn':  # the player's own turn ends and is given up
                turn.request_supersession('player_acted'); live.close_live_turn_scope(turn)
            elif scenario['meanwhile'] == 'load':
                live.bump_game_epoch('restore')
            elif scenario['meanwhile'] == 'quit':
                work.stop_requested.set()
            thread.join(60)
            if scenario['meanwhile'] != 'turn':
                live.close_live_turn_scope(turn)
            result.update(build=live._spend_is_build(work), seconds=time.monotonic()-started, sends=work.provider_generations, over=work.quiescent.is_set() and not thread.is_alive())
        elif scenario.get('parallel'):
            from concurrent.futures import ThreadPoolExecutor
            from contextvars import copy_context
            def call_one():
                return capture.capture_and_fanout('T092',api_client.create_completion,
                    messages=[{'role':'user','content':'Parallel fixture'}],model='ignored',
                    _request_provider='lmstudio',_live_selected='required',
                    _detached_scope=live.LiveTurnScope(),_detached_status=statuses.append)
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures=[executor.submit(copy_context().run,call_one) for _ in range(2)]
                answers=[future.result().choices[0].message.content for future in futures]
            result={'kind':'success','answers':answers}
        elif scenario.get('wizard'):
            from utils import startup_wizard as wizard
            conversation=[{'role':'system','content':'Fixture character interview'},{'role':'user','content':'I choose a fighter.'}]
            if scenario['wizard']=='interview':
                content=wizard.get_ai_response(conversation,persist_response=False,live_scope=scope)
            elif scenario['wizard']=='review':
                import inspect, copy
                proposal={'decision':'continue_interview'}
                review_kwargs={'live_scope':scope}
                # PR579 adds explicit authorship provenance; transport fixtures
                # exercise either public interface without changing production.
                parameters=inspect.signature(wizard._review_startup_response).parameters
                if 'authored_proposal' in parameters:
                    assert 'normalization_provenance' in parameters
                    review_kwargs.update(authored_proposal=copy.deepcopy(proposal),
                                         normalization_provenance={})
                content=json.dumps(wizard._review_startup_response(
                    conversation,proposal,{},**review_kwargs))
            else:
                content=json.dumps(wizard.get_ai_starting_location({'moduleName':'Fixture'},live_scope=scope))
            result={'kind':'success','content':content}
        else:
            response=capture.capture_and_fanout(scenario.get('task','T092'),api_client.create_completion,
                messages=[{'role':'system','content':'Fixture instructions'},{'role':'user','content':'Character setup '+('x'*90000 if scenario.get('large') else '')}],
                model='ignored-callsite-model',response_format=scenario.get('response_format'),
                _request_provider=scenario.get('provider','lmstudio'),
                _detached_scope=scope,_detached_status=statuses.append,_live_authority_check=None if scenario.get("sync") else authority,
                _live_selected=False if scenario.get("sync") else "required")
            usage.track_module_build_response(response,task_id=scenario.get('task','T092'),provider=scenario.get('provider','lmstudio'))
            result={'kind':'success','model':response.model,'provider':response.provider,'content':response.choices[0].message.content,'usage':response.usage.model_dump()}
except Exception as exc:
    result={'kind':type(exc).__name__, 'error':str(exc)}
waiting_child.drop()
assert all(p.poll() is not None for p in ahead), 'A waiting child was left behind'
result.update(child_pids=[p.pid for p in children],envelopes=envelopes,statuses=statuses,children_reaped=all(p.poll() is not None for p in children),children=len(children),global_scope_untouched=live.get_live_turn_scope() is None,
    usage_rows=[json.loads(line) for line in Path('fixture-usage.jsonl').read_text().splitlines()] if Path('fixture-usage.jsonl').exists() else [])
result['capture_records']=[json.loads(p.read_text()) for p in Path('model_captures').glob('T*.json')]
for directory in ('debug','model_captures'):
    for path in Path(directory).rglob('*'):
        if path.is_file():
            assert 'fixture-token' not in path.read_text(errors='replace'), 'Credential leaked into diagnostics'
assert 'fixture-token' not in json.dumps(result)
Path('result.json').write_text(json.dumps(result))
'''


@pytest.fixture
def staged_project(tmp_path):
    for name in ('core', 'utils', 'updates', 'schemas'):
        shutil.copytree(ROOT / name, tmp_path / name,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for path in ROOT.glob('*.py'):
        if path.name != 'config.py':
            shutil.copy2(path, tmp_path / path.name)
    (tmp_path / 'config.py').write_text(
        "from model_config import *\nOPENAI_API_KEY='fixture-token'\nGEMINI_API_KEY='fixture-token'\n")
    (tmp_path / 'keyring.py').write_text(
        "def get_keyring(): raise RuntimeError('No credential backend in fixture')\n")
    return tmp_path


def _worker_env(sdk):
    # Inherit platform plumbing only, never operator credentials or proxies.
    env = {key: value for key, value in os.environ.items() if key.upper() in
           {'PATH','SYSTEMROOT','WINDIR','LANG','LC_ALL','TEMP','TMP','TMPDIR','LD_LIBRARY_PATH'}}
    env.update(PYTHONPATH=str(sdk), PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1',
               NEQ_MULTI_MODEL_CAPTURE='0', NEQ_MODEL_EVAL_PRIMARY='')
    return env


def test_provider_child_waits_for_payload_outside_project(staged_project, tmp_path_factory):
    """#2514: before the child reads stdin, the project is not on sys.path."""
    env = _worker_env(staged_project)
    del env['PYTHONPATH']
    script = staged_project / 'utils/capture/live_provider_call.py'
    with subprocess.Popen(
        [sys.executable, str(script), '--provider-child'],
        cwd=tmp_path_factory.mktemp('separate-game'), env=env,
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    ) as child:
        try:
            child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            # Stdin remains open with no request. Reap only this child.
            child.kill()
            child.wait(timeout=5)
        else:
            pytest.fail(f"Provider child exited before input ({child.returncode}): "
                        f"{child.stderr.read().decode(errors='replace')}")


@pytest.mark.parametrize('script,option', [
    ('core/generators/combat_builder.py', '--result-file'),
    ('core/generators/monster_builder.py', '--party-level'),
    ('run_headless.py', 'serve'),
    ('web/web_interface.py', '--toolkit'),
])
def test_script_child_reaches_argument_parser(staged_project, installed_openai_sdk,
                                               tmp_path_factory, script, option):
    cwd = tmp_path_factory.mktemp('game')
    (cwd / 'modules/logs').mkdir(parents=True)
    env = _worker_env(installed_openai_sdk)
    if script.startswith('web/'):
        (staged_project / 'web').mkdir()
        for module in (ROOT / 'web').glob('*.py'):
            shutil.copy2(module, staged_project / 'web')
        engine = 'firelight-apply.exe' if os.name == 'nt' else 'firelight-apply'
        env['FIRELIGHT_APPLY_BINARY'] = str(ROOT / 'bin' / engine)
    proc = _run_fixture_worker([sys.executable, str(staged_project / script), '--help'],
                               cwd=cwd, env=env)
    assert proc.returncode == 0, proc.stderr
    assert option in proc.stdout


@pytest.fixture
def run_case(staged_project, installed_openai_sdk):
    tmp_path = staged_project
    (tmp_path / 'worker.py').write_text(WORKER)
    area=tmp_path/'modules/Fixture/areas'
    area.mkdir(parents=True)
    (area/'A.json').write_text(json.dumps({'areaId':'A','areaName':'Fixture Area','locations':[{'locationId':'A01','name':'Fixture Entry'}]}))
    def run(scenario=None, plan=None, endpoint=None, *, cwd=None):
        cwd = cwd or tmp_path
        scenario=scenario or {}
        if scenario.get('creator') == 'shipped':
            source = ROOT / 'modules' / 'Keep_of_Doom'
            candidate = tmp_path / 'modules' / source.name
            (candidate / 'areas').mkdir(parents=True)
            for master in (source / 'areas').glob('*_BU.json'):
                shutil.copy2(master, candidate / 'areas' / master.name)
            shutil.copy2(source / 'module_context.json', candidate / 'module_context.json')
            shutil.copy2(source / 'module_plot_BU.json', candidate / 'module_plot.json')
        settings={'model_provider':scenario.get('provider','lmstudio'),
                  'local_base_url':'https://openrouter.invalid/api/v1',
                  'local_model':'fixture/openrouter-model','local_api_key':'fixture-token'}
        settings.update(endpoint or {})
        (tmp_path / 'user_settings.json').write_text(json.dumps(settings))
        (cwd / 'scenario.json').write_text(json.dumps(scenario))
        (cwd / 'http-plan.json').write_text(json.dumps(plan or {}))
        env = _worker_env(installed_openai_sdk)
        proc=_run_fixture_worker([sys.executable,str(tmp_path/'worker.py')],
                                 cwd=cwd,env=env,timeout=WORKER_TIMEOUT)
        assert proc.returncode==0, proc.stderr
        assert 'fixture-token' not in proc.stdout + proc.stderr
        records=sorted((cwd/'http-requests').glob('*.json'),key=lambda path:int(path.stem)) if (cwd/'http-requests').is_dir() else []
        requests=[json.loads(path.read_text()) for path in records]
        for request in requests:
            assert '_request_local_endpoint' not in request['body']
        result=json.loads((cwd/'result.json').read_text())
        result['http_requests']=requests
        result['fixture_dir']=str(cwd)
        result['usage_rows']=[row for row in result['usage_rows'] if 'total_tokens' in row]
        assert result['children_reaped']
        assert result['global_scope_untouched']
        return result
    return run


@pytest.mark.skipif(sys.platform != 'linux', reason='Uses /proc to verify descendant exit')
@pytest.mark.parametrize('failure', ['timeout', 'interrupt'])
def test_fixture_failure_stops_owned_descendants(tmp_path, monkeypatch, failure):
    child = tmp_path / 'fixture-child.py'
    child.write_text('import time\ntime.sleep(120)\n')
    worker = tmp_path / 'fixture-worker.py'
    worker.write_text(
        "import json,os,subprocess,sys,time\nfrom pathlib import Path\n"
        "p=subprocess.Popen([sys.executable,'fixture-child.py'])\n"
        "Path('owned.json').write_text(json.dumps([os.getpid(),p.pid]))\n"
        "try: time.sleep(120)\n"
        "finally: p.kill(); p.wait()\n"
    )
    original_communicate = subprocess.Popen.communicate

    def wait_for_owned_children(process, timeout):
        deadline = time.monotonic() + 10
        while not (tmp_path / 'owned.json').exists():
            assert time.monotonic() < deadline, 'Fixture worker did not start'
            time.sleep(0.01)
        if failure == 'interrupt':
            raise KeyboardInterrupt
        return original_communicate(process, timeout=0.05)

    monkeypatch.setattr(subprocess.Popen, 'communicate', wait_for_owned_children)
    expected = KeyboardInterrupt if failure == 'interrupt' else subprocess.TimeoutExpired
    with pytest.raises(expected):
        _run_fixture_worker([sys.executable, str(worker)], cwd=tmp_path, env={}, timeout=25)

    def still_running(pid):
        try:
            return Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1][0] != 'Z'
        except FileNotFoundError:
            return False

    for pid in json.loads((tmp_path / 'owned.json').read_text()):
        # An orphan zombie can briefly await the OS reaper; it cannot execute
        # or retain pipes. Never signal a PID discovered by scanning /proc.
        deadline = time.monotonic() + 2
        while still_running(pid):
            assert time.monotonic() < deadline, 'Owned fixture descendant survived cleanup'
            time.sleep(0.01)


@pytest.mark.parametrize('task',['T092','T093'])
def test_custom_provider_live_child_control(run_case,task):
    result=run_case({'task':task,'large':True})
    assert result['kind']=='success'
    assert result['model']=='fixture/openrouter-model'
    assert result['provider']=='lmstudio'
    assert result['children']==1
    assert len(result['http_requests'])==1
    request=result['http_requests'][0]
    assert request['url']=='https://openrouter.invalid/api/v1/chat/completions'
    assert request['auth_matches']
    assert request['body']['model']=='fixture/openrouter-model'
    assert 'response_format' not in request['body']
    assert len(result['usage_rows'])==1


@pytest.mark.parametrize('scenario',[{'change_settings':True},{'retry_change':True}])
def test_custom_request_freezes_endpoint_key_and_model(run_case,scenario):
    result=run_case(scenario, {'statuses':[503,200]} if scenario.get('retry_change') else {})
    assert result['kind']=='success', result
    assert all(r['url']=='https://openrouter.invalid/api/v1/chat/completions' and r['auth_matches'] and r['body']['model']=='fixture/openrouter-model' for r in result['http_requests'])
    assert len(result['usage_rows'])==1


@pytest.mark.parametrize('scenario',[{'cancel':True},{'authority':'after'}])
def test_custom_cancellation_and_authority_reap_child(run_case,scenario):
    result=run_case(scenario,{'block':True})
    assert result['kind']=='LiveProviderSuperseded'
    assert result['children']==1
    assert len(result['http_requests'])==1
    assert not result['usage_rows']


def test_custom_superseded_authority_never_spawns(run_case):
    result=run_case({'authority':'before'})
    assert result['kind']=='LiveProviderSuperseded'
    assert not result['children']
    assert not result['http_requests']
    assert not result['usage_rows']


@pytest.mark.parametrize('provider',['openai','legacy','gemini'])
def test_cloud_live_child_routing_unchanged(run_case,provider,tmp_path_factory):
    # Keep the game directory outside the worker's source tree.
    result=run_case({'provider':provider}, cwd=tmp_path_factory.mktemp('game'))
    assert result['kind']=='success',result
    assert result['provider']==provider
    assert result['children']==1
    assert len(result['http_requests'])==1
    assert len(result['usage_rows'])==1
    request=result['http_requests'][0]
    assert json.loads(result['content']) == {'ok': True}
    assert result['child_pids']==[request['pid']]
    assert not request['project_visible_at_start']
    assert 'openrouter.invalid' not in request['url']
    assert request['auth_matches']


@pytest.mark.parametrize('endpoint,expected_model',[
    ({'local_base_url':'http://localhost:1234/v1','local_api_key':'not-needed','local_model':''},'local-model'),
    ({'local_base_url':'http://localhost:1234/v1','local_api_key':'not-needed','local_model':'local/model'},'local/model'),
])
def test_lm_studio_model_and_default_json_mode(run_case,endpoint,expected_model):
    # #2090: T092's json_object goes to a Local/Custom server as the game's own reply schema.
    result=run_case({'response_format':{'type':'json_object'}},endpoint=endpoint)
    assert result['kind']=='success'
    assert result['model']==expected_model
    request=result['http_requests'][0]
    assert request['url']=='http://localhost:1234/v1/chat/completions'
    sent=request['body']['response_format']
    assert sent['type']=='json_schema'
    assert sent['json_schema']['name']=='startup_response' and sent['json_schema']['strict'] is True
    assert sent['json_schema']['schema']['required']==['version','decision','narration','confirmation']
    assert len(result['usage_rows'])==1
    # Any other task asking json_object still gets no response_format.
    other=run_case({'task':'T124','response_format':{'type':'json_object'}},endpoint=endpoint)
    assert other['kind']=='success'
    assert 'response_format' not in other['http_requests'][-1]['body']


def test_custom_preserves_explicit_json_schema_and_private_metadata(run_case):
    schema={'type':'json_schema','json_schema':{'name':'fixture','schema':{'type':'object'}}}
    result=run_case({'response_format':schema,'capture':True})
    assert result['kind']=='success'
    assert result['http_requests'][0]['body']['response_format']==schema
    assert not any(key.startswith('_') for key in result['http_requests'][0]['body'])
    assert len(result['capture_records'])==1
    assert '_request_local_endpoint' not in json.dumps(result['capture_records'])
    assert len(result['usage_rows'])==1


@pytest.mark.parametrize('status,disposition',[(401,'deterministic'),(400,'deterministic')])
def test_completed_http_error_hands_back_without_transport_loop(run_case,status,disposition):
    result=run_case(plan={'statuses':[status]})
    assert result['kind']=='LiveProviderCompletedError'
    assert result['children']==1
    assert result['envelopes'][0]['http_status']==status
    assert result['envelopes'][0]['disposition']==disposition
    assert not result['usage_rows']


def test_retryable_http_reissues_with_one_usage_receipt(run_case):
    result=run_case(plan={'statuses':[503,200]})
    assert result['kind']=='success'
    assert result['children']==2
    assert result['envelopes'][0]['disposition']=='retryable_http'
    assert len(result['usage_rows'])==1
    assert result['usage_rows'][0]['total_tokens']==7


@pytest.mark.parametrize('wizard,content',[
    ('interview','Choose your background.'),
    ('review',json.dumps({'version':1,'accepted':True,'feedback':'','needs_player_clarification':False})),
    ('location',json.dumps({'areaId':'A','areaName':'Proposed name','locationId':'A01','locationName':'Proposed entry','weather':'Clear','politicalClimate':'Calm'})),
])
def test_actual_wizard_calls_with_parent_resolved_credential(run_case,wizard,content):
    result=run_case({'wizard':wizard,'parent_credential':True},
                    {'content':content,'require_key':True},
                    {'local_api_key':''})
    assert result['kind']=='success',result
    assert result['children']==1
    assert len(result['http_requests'])==1
    assert result['http_requests'][0]['auth_matches']
    assert result['envelopes'][0]['task_id']==('T093' if wizard=='location'
                                               else 'T124' if wizard=='review' else 'T092')
    assert len(result['usage_rows'])==1
    if wizard=='location':
        assert json.loads(result['content'])['locationName']=='Fixture Entry'
    elif wizard=='review':
        assert json.loads(result['content'])['accepted'] is True
    else:
        assert result['content']==content


def test_completed_response_after_supersession_is_not_counted(run_case):
    result=run_case({'cancel_after_response':True})
    assert result['kind']=='LiveProviderSuperseded'
    assert result['children']==1
    assert not result['usage_rows']


def test_independent_provider_calls_remain_parallel(run_case):
    result=run_case({'parallel':True},{'overlap':OVERLAP_SECONDS})
    assert result['kind']=='success',result
    assert result['answers']==['{"ok":true}','{"ok":true}']
    assert result['children']==2
    assert len(result['http_requests'])==2, result['fixture_dir']
    assert len({r['pid'] for r in result['http_requests']})==2, result['fixture_dir']
    assert len(result['usage_rows'])==2


SMITHIES = ["Relight the first smithy", "Relight the second smithy", "Relight the third smithy"]


def test_a_creation_sends_its_quest_calls_side_by_side(run_case):
    result = run_case({"side_by_side": SMITHIES, "provider": "openai"},
                      {"overlap": OVERLAP_SECONDS, "together": 3, "own_answer": SMITHIES})
    assert result["kind"] == "success", result
    assert result["answers"] == [{"asked": mark} for mark in SMITHIES]
    assert len({request["pid"] for request in result["http_requests"]}) == 3 == result["sends"]
    assert result["beats"][-1] == [3, 3] and not result["statuses"]
    assert {request["body"]["reasoning"]["effort"] for request in result["http_requests"]} == {"low"}
    assert len(result["usage_rows"]) == 3


def test_one_quest_call_that_never_ends_costs_only_itself(run_case):
    result = run_case({"side_by_side": SMITHIES, "provider": "openai", "limit": 15},
                      {"alive": SMITHIES[1], "own_answer": SMITHIES})
    assert result["answers"] == [{"asked": SMITHIES[0]}, None, {"asked": SMITHIES[2]}], result
    assert 15 <= result["seconds"] < 25
    assert result["sends"] == len(result["http_requests"]) == 3  # it is not sent again
    assert len(result["beats"]) > 5 and result["beats"][-1] == [3, 3]  # and the waiting is told
    assert result["stop"] is None


def test_a_quest_call_may_be_silent_for_ten_seconds_before_it_is_sent_again(monkeypatch):
    from utils import response_times
    from utils.capture import live_provider_call as live
    monkeypatch.setattr(response_times, "first_window", lambda *_: None)
    assert live.ladder_windows("T134", "openai", "low", advisory=True)[0] == 10


def test_a_quest_call_has_its_own_limit_and_not_that_of_other_advisory_calls(run_case):
    result = run_case({"side_by_side": SMITHIES[:1], "provider": "openai", "optional_total": 2},
                      {"delay_first": 5, "own_answer": SMITHIES})
    assert result["answers"] == [{"asked": SMITHIES[0]}] and result["sends"] == 1, result


ALONG = "Oda hooks the keys to her belt and falls in at your side. Tarn stays with his fire."
COME = json.dumps({"alongside": [{"id": "occ:Three_Cold_Forges/V02/oda", "answer": "comes"},
                                 {"id": "occ:Three_Cold_Forges/V02/tarn", "answer": "stays"}]})
SAID = {"occ:Three_Cold_Forges/V02/oda": "comes", "occ:Three_Cold_Forges/V02/tarn": "stays"}


def test_who_comes_along_is_asked_once_and_recorded(run_case):
    """The request is the replayed one (kit 285): the words, the two places and the people by id, nothing else."""
    result = run_case({"along": ALONG, "provider": "openai", "capture": True, "gateway": True}, {"content": COME})
    assert result["answers"] == SAID and result["once"] and result["sends"] == 1, result
    request, = result["http_requests"]
    assert request["call_site"] == "T135" and request["url"].startswith("https://gateway.invalid/")
    body = request["body"]
    # The replayed words: changing them asks for a new replay.
    assert hashlib.sha256(body["input"][0]["content"].encode()).hexdigest() == (
        "2b56accbe6489aca0244a6e64d0f7d51394668a86297a759c150ae116e697bef")
    assert body["reasoning"] == {"effort": "low"} and [m["role"] for m in body["input"]] == ["system", "user"]
    assert json.loads(body["input"][1]["content"]) == {
        "from": "Deepvein Smithy", "to": "Stonebrow Smithy", "passage": ALONG, "people": [
            {"id": "occ:Three_Cold_Forges/V02/oda", "name": "Reeve Oda Brack"},
            {"id": "occ:Three_Cold_Forges/V02/tarn", "name": "Tarn Hollis"}]}
    assert body["text"]["format"]["schema"]["properties"]["alongside"]["items"]["properties"]["id"]["enum"] == list(SAID)
    assert len(result["capture_records"]) == 1 and "T135" in json.dumps(result["capture_records"])
    assert not result["statuses_of_the_turn"] and len(result["usage_rows"]) == 1


@pytest.mark.parametrize("plan", [{"statuses": [429, 200]}, {"statuses": [500, 200]}, {"statuses": [401, 200]},
                                  {"content": "Oda comes."}, {"content": '{"alongside": 3}'}])
def test_a_refusal_or_an_unreadable_answer_on_who_comes_along_is_not_asked_again(run_case, plan):
    result = run_case({"along": ALONG, "provider": "openai"}, dict({"content": COME}, **plan))
    assert (result["kind"], result["answers"], result["once"]) == ("success", {}, True), result
    assert len(result["http_requests"]) == 1 == result["sends"] and not result["statuses_of_the_turn"]


@pytest.mark.parametrize("plan", [{"quiet": 1}, {"cut_short": 1}])
def test_a_silent_or_broken_answer_on_who_comes_along_is_asked_for_once_more(run_case, plan):
    result = run_case({"along": ALONG, "provider": "openai"}, dict(plan, content=COME))
    assert len(result["http_requests"]) == 2 == result["sends"], result
    assert result["answers"] == SAID and result["seconds"] < 7 and not result["statuses_of_the_turn"]


def test_who_comes_along_is_never_sent_a_third_time(run_case, monkeypatch):
    from utils import response_times
    from utils.capture import live_provider_call as live
    monkeypatch.setattr(response_times, "first_window", lambda *_: None)
    assert live.ladder_windows("T135", "openai", "low", advisory=True) == (2, 3)
    result = run_case({"along": ALONG, "provider": "openai"}, {"cut_short": 9, "content": COME})
    assert result["answers"] == {} and len(result["http_requests"]) == 2 == result["sends"], result


@pytest.mark.parametrize("plan, sends", [({"quiet": 9}, 2), ({"alive": "Oda"}, 1), ({"block": True}, 1)])
def test_who_comes_along_never_takes_longer_than_five_seconds(run_case, plan, sends):
    result = run_case({"along": ALONG, "provider": "openai"}, plan)
    assert result["answers"] == {} and 4.5 <= result["seconds"] < 7, result
    assert len(result["http_requests"]) == sends


def test_an_accepted_move_waits_one_second_for_who_comes_along(run_case):
    result = run_case({"along": ALONG, "provider": "openai", "review_is_over": True}, {"block": True})
    assert result["answers"] == {} and 1 <= result["seconds"] < 1.5 and result["sends"] <= 1, result


def test_a_local_model_has_no_limit_for_a_quest_call(run_case):
    result = run_case({"side_by_side": SMITHIES[:1], "limit": 2}, {"delay_first": 5, "own_answer": SMITHIES})
    assert result["answers"] == [{"asked": SMITHIES[0]}] and result["sends"] == 1, result


def test_the_limit_of_a_quest_call_holds_for_gemini_too(run_case):
    result = run_case({"side_by_side": SMITHIES[:1], "provider": "gemini", "limit": 6}, {"block": True})
    assert result["answers"] == [None] and result["sends"] == 1 and 6 <= result["seconds"] < 15, result


def test_waiting_for_the_players_turn_is_not_the_calls_own_time(run_case):
    result = run_case({"side_by_side": SMITHIES[:1], "provider": "openai", "limit": 6, "player_turn": 7},
                      {"alive": SMITHIES[0]})
    assert result["answers"] == [None] and result["sends"] == 1 and result["seconds"] >= 13, result


@pytest.mark.parametrize("plan", [{"statuses": [500]}, {"statuses": [401]}, {"content": "no list at all"}])
def test_quest_calls_without_an_answer_never_end_the_creation(run_case, plan):
    result = run_case({"side_by_side": SMITHIES[:1], "provider": "openai"}, plan)
    assert (result["kind"], result["answers"], result["stop"]) == ("success", [None], None), result


@pytest.mark.parametrize(("stop", "kind"), [("cancel_pressed", "RuntimeError"), ("stop_hook", "RuntimeError"),
                                            ("cancel", "LiveProviderSuperseded")])
def test_a_stop_ends_every_quest_call(run_case, stop, kind):
    result = run_case({"side_by_side": SMITHIES, "provider": "openai", stop: True},
                      {"alive": "smithy", "own_answer": SMITHIES})
    assert result["kind"] == kind, result
    assert result["children"] == 3 and result["seconds"] < 20


def test_work_beside_the_game_does_not_care_how_a_turn_ends(run_case):
    """How a new adventure's places look later (core/generators/finished_places.py): the real sender, outside a build."""
    result = run_case({"side_work": SMITHIES, "provider": "openai", "meanwhile": "turn"},
                      {"overlap": OVERLAP_SECONDS, "together": 3, "own_answer": SMITHIES})
    assert (result["kind"], result["over"], result["sends"]) == ("success", True, 3), result
    assert result["build"]  # the cost line of the turn does not count it
    assert result["answers"] == [{"asked": mark} for mark in SMITHIES] and not result["statuses"]


@pytest.mark.parametrize("meanwhile", ["load", "quit"])
def test_work_beside_the_game_ends_with_its_game(run_case, meanwhile):
    result = run_case({"side_work": SMITHIES, "provider": "openai", "meanwhile": meanwhile},
                      {"alive": "smithy", "own_answer": SMITHIES})
    assert (result["kind"], result["over"]) == ("LiveProviderSuperseded", True) and result["seconds"] < 20, result
    assert not result["statuses"]


def test_a_local_model_gets_the_quest_calls_one_after_the_other(run_case):
    result = run_case({"side_by_side": SMITHIES}, {"own_answer": SMITHIES, "count_running": True})
    assert result["answers"] == [{"asked": mark} for mark in SMITHIES], result
    assert [request["running"] for request in result["http_requests"]] == [1, 1, 1]


def test_calls_in_flight_side_by_side_are_counted_until_the_last_one_ends(monkeypatch):
    from utils.capture import live_provider_call as live
    fence = live.BuildFence(None, live.game_epoch())
    fence.build_yield, fence.local_wait = live.BuildYield(fence, extra_scopes=lambda: ()), True
    monkeypatch.setattr(live, "_active_build_fence", fence)
    monkeypatch.setattr(live, "_current_build_fence", lambda: fence)
    monkeypatch.setattr(live, "_game_busy_operations", lambda _more=None: ())
    first, second = live.begin_build_attempt(), live.begin_build_attempt()
    live.end_build_attempt(first)
    assert live.local_build_attempt_in_flight()  # the player's turn still waits for the other one
    live.end_build_attempt(second)
    assert not live.local_build_attempt_in_flight()


def test_calls_that_wait_side_by_side_count_a_second_once(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from utils.capture import live_provider_call as live
    fence = live.BuildFence(None, live.game_epoch())
    waiting = live.BuildYield(fence, beat=0.02, max_turns=99, max_seconds=0.6)
    monkeypatch.setattr(live, "_game_busy_operations", lambda _more=None: ("the player's turn",))
    started = time.monotonic()
    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(lambda _n: waiting.wait_before_attempt(), range(4))) == ["time"] * 4
    assert time.monotonic() - started >= 0.6


def test_non_live_local_path_keeps_existing_routing(run_case):
    result=run_case({'sync':True})
    assert result['kind']=='success'
    assert result['children']==0
    assert result['model']=='fixture/openrouter-model'
    assert result['http_requests'][0]['auth_matches']
    assert len(result['usage_rows'])==1


@pytest.mark.parametrize("provider", ["openai", "legacy", "gemini"])
def test_creator_mark_wire_projection_and_prompt_pin(run_case, provider):
    from hashlib import sha256

    result = run_case({"creator": "ok", "provider": provider, "capture": True},
                      {"content": '{"inServiceHomeIds":["person-1"]}'})
    assert result["status"] == "selected" and result["selected"] == ["person-1"], result
    assert result["children"] == len(result["http_requests"]) == 1
    assert not result["capture_records"]
    body = result["http_requests"][0]["body"]
    if provider == "openai":
        assert body["model"] == "gpt-6-luna"
        assert body["reasoning"] == {"effort": "low"}
    if provider == "gemini":
        instruction = body["systemInstruction"]["parts"][0]["text"]
        data = body["contents"][0]["parts"][0]["text"]
        assert len(body["contents"]) == 1
    else:
        system, user = body["input"] if provider == "openai" else body["messages"]
        assert [system["role"], user["role"]] == ["system", "user"]
        instruction, data = system["content"], user["content"]
    raw = instruction.encode("utf-8")
    assert len(raw) == 476 and not raw.endswith(b"\n")
    assert sha256(raw).hexdigest() == "e93b9b73cf4bafaa5be281353c906b5bb7718b5a6847700d63b19f80baa43bdd"
    assert json.loads(data) == {
        "people": [{"id": "person-1",
                    "person": {"name": "Aster", "description": "Holds the gate.", "attitude": "friendly"},
                    "scene": {"name": "Gate", "description": "Gate notes."}}],
        "plot": {"plotTitle": "Gate work", "plotPoints": [{"id": "PP001", "description": "Open the gate."}]},
    }
    assert "SENTINEL" not in json.dumps(body)
    assert not {"max_tokens", "max_completion_tokens", "max_output_tokens", "maxOutputTokens"} & body.keys()
    assert "maxOutputTokens" not in body.get("generationConfig", {})


@pytest.mark.parametrize(("case", "provider", "reason"), [
    ("literal", "openai", "instruction_unavailable"),
    ("oversize", "openai", "input_too_large"),
    ("no-candidates", "openai", "no_eligible_people"),
    ("reserve", "openai", "advisory_reserve"),
    ("admission", "openai", "deadline"),
    ("ok", "lmstudio", "unsupported_adapter"),
])
def test_creator_mark_zero_sends(run_case, case, provider, reason):
    result = run_case({"creator": case, "provider": provider})
    assert result["status"] == reason, result
    assert result["selected"] == [] and result["stop"] is None
    assert result["children"] == 0 and result["http_requests"] == []
    if case == "oversize":
        assert result["request_size"] == 131073


def test_creator_mark_sends_full_shipped_module(run_case):
    result = run_case({"creator": "shipped", "provider": "openai"}, {"content": '{"inServiceHomeIds":[]}'})
    assert result["status"] == "no_selection" and result["selected"] == [], result
    assert result["children"] == len(result["http_requests"]) == 1
    messages = result["http_requests"][0]["body"]["input"]
    assert len(json.dumps(messages, ensure_ascii=True, separators=(",", ":")).encode("utf-8")) == 67425
    assert "completedScenes" not in messages[1]["content"] and "wisps of shadow are left" not in messages[1]["content"]
    packet = json.loads(messages[1]["content"])
    assert any(row["scene"].get("dmInstructions") for row in packet["people"])


@pytest.mark.parametrize(("plan", "reason"), [
    ({"content": ""}, "empty"),
    ({"content": '{"inServiceHomeIds":[]}', "finish": "refused"}, "refused"),
    ({"content": '{"inServiceHomeIds":["person-1"]}', "finish": "length"}, "non_success_finish"),
    ({"content": '   ' + 'x' * 4100}, "answer_too_large"),
    ({"content": '```json\n{"inServiceHomeIds":[]}\n```'}, "fenced_answer"),
    ({"content": '{"inServiceHomeIds":[],"inServiceHomeIds":["person-1"]}'}, "duplicate_key"),
    ({"content": '{"inServiceHomeIds":["person-1","person-1"]}'}, "duplicate_id"),
    ({"content": '{"inServiceHomeIds":["person-1","unbound"]}'}, "unbound_id"),
    ({"content": '{"inServiceHomeIds":["person-1"]'}, "invalid_json"),
    ({"statuses": [400, 200], "error_code": "invalid_prompt"}, "provider_refused"),
    ({"statuses": [401, 200]}, "provider_refused"),
    ({"statuses": [429, 200], "error_code": "insufficient_quota"}, "provider_refused"),
])
def test_creator_mark_failures_never_retry_or_stop_the_ordinary_call(run_case, plan, reason):
    result = run_case({"creator": "ok", "provider": "openai", "after": bool(plan.get("statuses"))}, plan)
    assert result["stop"] is None, (result["kind"], result["stop"])
    assert result.get("status") == reason and result["selected"] == [], result
    if plan.get("statuses"):
        assert len(result["http_requests"]) == 2 and result["ordinary"] == {"ok": True}
        assert result["http_requests"][1]["body"]["input"][1]["content"] == "Ordinary T122 fixture"
    else:
        assert len(result["http_requests"]) == 1


@pytest.mark.parametrize("provider", ["openai", "legacy", "gemini"])
def test_creator_mark_does_not_follow_redirects(run_case, provider):
    result = run_case({"creator": "ok", "provider": provider}, {"statuses": [307, 200]})
    assert result["kind"] == "creator" and not result["selected"]
    assert result["stop"] is None and len(result["http_requests"]) == 1


def test_creator_mark_late_answer_is_reaped(run_case):
    result = run_case({"creator": "late", "provider": "openai"},
                      {"content": '{"inServiceHomeIds":["person-1"]}', "delay_first": 4})
    assert result["status"] == "deadline" and not result["selected"]
    assert result["children"] == len(result["http_requests"]) == 1


@pytest.mark.parametrize(("case", "cancel_after_response", "kind", "sends"), [
    ("latched", False, "BuildConnectionStopped", 0),
    ("ok", True, "LiveProviderSuperseded", 1),
])
def test_creator_mark_preserves_stops(run_case, case, cancel_after_response, kind, sends):
    result = run_case({"creator": case, "provider": "openai",
                       "cancel_after_response": cancel_after_response},
                      {"content": '{"inServiceHomeIds":["person-1"]}'})
    assert result["kind"] == kind, result
    assert len(result["http_requests"]) == sends
    assert result["stop"] == ("bad_key" if case == "latched" else None)


def test_an_answered_child_does_not_make_the_player_wait_for_its_teardown(run_case):
    result = run_case({"provider": "openai"}, {"slow_teardown": True})
    assert result["kind"] == "success", result
    assert not (Path(result["fixture_dir"]) / "teardown-ran").exists()


@pytest.mark.parametrize(("change", "dropped", "same_child", "children"), [
    ("nothing", False, True, 2),
    ("settings", True, False, 2),
    ("provider", True, False, 2),
    ("key", True, False, 2),
    ("forgotten_key", True, False, 2),
    ("idle", True, False, 2),
    ("off", False, False, 2),
    ("little_memory", False, False, 2),
    ("unknown_memory", False, False, 2),
    ("memory_runs_short", True, False, 2),
    # It ends after the call took it: the same try goes on with its own child.
    ("dies", False, True, 3),
])
def test_the_child_started_ahead(run_case, change, dropped, same_child, children):
    result = run_case({"provider": "openai", "ahead": change})
    assert result["kind"] == "success", result
    assert (result["dropped"], result["same_child"], result["children"]) == (dropped, same_child, children)
    # Every call reached the provider once, and no try counted as failed.
    assert len(result["http_requests"]) == 2 and not result["envelopes"]


def test_a_child_started_ahead_gets_the_withheld_environment_with_its_request(run_case):
    result = run_case({"provider": "openai", "ahead": "nothing"})
    assert result["same_child"] and len(result["http_requests"]) == 2
    assert [request["environment"] for request in result["http_requests"]] == ["held-back-until-the-request"] * 2


def test_the_free_memory_of_this_machine_is_known():
    from utils.capture import waiting_child

    assert sys.platform == "darwin" or waiting_child.free_mb() > 0


MB = 2**20
UNIFIED = "/sys/fs/cgroup"
OLDER = "/sys/fs/cgroup/memory"


@pytest.mark.skipif(sys.platform != "linux", reason="control groups are Linux")
@pytest.mark.parametrize("groups,files,free", [
    ("0::/\n", {}, 8000),
    ("0::/\n", {UNIFIED + "/memory.max": "max"}, 8000),
    # The world's own limit, less what it uses; file cache can be given back.
    ("0::/\n", {UNIFIED + "/memory.max": 500 * MB, UNIFIED + "/memory.current": 300 * MB}, 200),
    ("0::/\n", {UNIFIED + "/memory.max": 500 * MB, UNIFIED + "/memory.current": 300 * MB,
                UNIFIED + "/memory.stat": "anon 5\ninactive_file %d\n" % (100 * MB)}, 300),
    # A limit further up holds too, and so does the softer one.
    ("0::/worlds/one\n", {UNIFIED + "/worlds/one/memory.max": "max", UNIFIED + "/worlds/memory.max": 900 * MB,
                          UNIFIED + "/worlds/memory.current": 850 * MB}, 50),
    ("0::/one\n", {UNIFIED + "/one/memory.max": "max", UNIFIED + "/one/memory.high": 400 * MB,
                   UNIFIED + "/one/memory.current": 390 * MB}, 10),
    # The older layout, seen from inside a container: the path is the host's.
    ("4:cpu:/x\n5:memory:/docker/abc\n", {OLDER + "/memory.limit_in_bytes": 600 * MB,
                                          OLDER + "/memory.usage_in_bytes": 100 * MB}, 500),
    ("5:memory:/\n", {OLDER + "/memory.limit_in_bytes": 9223372036854771712,
                      OLDER + "/memory.usage_in_bytes": 100 * MB}, 8000),
    # A limit above the machine's memory changes nothing; one whose use is unknown leaves nothing to spare.
    ("0::/\n", {UNIFIED + "/memory.max": 64000 * MB, UNIFIED + "/memory.current": 0}, 8000),
    ("0::/\n", {UNIFIED + "/memory.max": 500 * MB}, 0),
])
def test_the_memory_limit_of_the_games_own_group_counts(monkeypatch, groups, files, free):
    import io
    from utils.capture import waiting_child

    shown = {"/proc/meminfo": "MemTotal: 1 kB\nMemAvailable: %d kB\n" % (8000 * 1024),
             "/proc/self/cgroup": groups, **{path: str(text) for path, text in files.items()}}

    def opened(path, **_kwargs):
        if path not in shown:
            raise FileNotFoundError(2, path)
        return io.StringIO(shown[path])

    monkeypatch.setattr(waiting_child, "open", opened, raising=False)
    assert waiting_child.free_mb() == free


def test_every_answer_restarts_the_idle_time_of_the_waiting_child(monkeypatch):
    from types import SimpleNamespace
    from utils.capture import waiting_child

    process = SimpleNamespace(poll=lambda: None, kill=lambda: None, wait=lambda timeout: 0, stdin=None, stdout=None)
    reader = SimpleNamespace(finished=False, ready=True, is_alive=lambda: False)
    started = []
    monkeypatch.setattr(waiting_child, "_waiting", None)
    monkeypatch.setattr(waiting_child, "free_mb", lambda: waiting_child.START_FREE_MB)
    try:
        for _ in range(2):
            waiting_child.prepare("openai", lambda packages: started.append(packages) or (process, reader))
            child = waiting_child._waiting
            assert time.monotonic() - child.last_used < 30
            child.last_used -= 60
    finally:
        waiting_child.drop()
    assert started == ["openai"]


@pytest.mark.parametrize("fault", ["kill", "wait", "join"])
def test_a_child_that_could_not_be_ended_is_never_taken(monkeypatch, fault):
    """A swallowed error leaves nothing of the old settings behind: the child is out of reach at once, and its stdin
    ends it. It never held a key: that comes with a request, and it gets none."""
    from types import SimpleNamespace
    from utils.capture import waiting_child

    process = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, env=waiting_child.environment())
    reader = SimpleNamespace(finished=False, ready=True, is_alive=lambda: False)

    def refuses(*_args):
        raise RuntimeError("the system refuses")

    monkeypatch.setattr(waiting_child, "_waiting", None)
    monkeypatch.setattr(waiting_child, "free_mb", lambda: waiting_child.START_FREE_MB)
    try:
        waiting_child.prepare("openai", lambda packages: (process, reader))
        child = waiting_child._waiting
        assert child is not None
        with monkeypatch.context() as patch:
            if fault == "join":
                patch.setattr(reader, "is_alive", refuses)
            else:
                patch.setattr(process, fault, refuses)
            waiting_child.drop()
        assert waiting_child._waiting is None and waiting_child.take("openai") is None
        assert process.wait(timeout=5) == (0 if fault == "kill" else -signal.SIGKILL)
    finally:
        process.kill()
        process.wait()


def test_a_folder_that_cannot_be_read_costs_no_answer(monkeypatch):
    """``prepare`` runs while a paid call is on its way and after its answer: it never raises."""
    from types import SimpleNamespace
    from utils.capture import waiting_child

    ended = []
    process = SimpleNamespace(poll=lambda: None, kill=lambda: ended.append(1), stdin=None, stdout=None,
                              wait=lambda timeout: 0)
    reader = SimpleNamespace(finished=False, ready=True, is_alive=lambda: False)

    def gone():
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(waiting_child, "_waiting", None)
    monkeypatch.setattr(waiting_child, "free_mb", lambda: waiting_child.START_FREE_MB)
    try:
        waiting_child.prepare("openai", lambda packages: (process, reader))
        with monkeypatch.context() as patch:
            patch.setattr(waiting_child.os, "getcwd", gone)
            waiting_child.prepare("openai", lambda packages: (process, reader))
            assert waiting_child.take("openai") is None and ended == [1]
    finally:
        waiting_child.drop()


def test_a_child_started_ahead_loads_nothing_of_the_game():
    script = ("import sys; sys.path.insert(0, %r); import live_provider_call as live; live._load_ahead('openai');"
              "print(sorted(m for m in sys.modules if m.split('.')[0] in"
              " ('config', 'model_config', 'core', 'utils', 'keyring')))" % str(ROOT / "utils" / "capture"))
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    assert done.stdout.strip() == "[]", done.stdout + done.stderr


@pytest.mark.parametrize("answered", [True, False], ids=["answered", "silent"])
def test_the_wait_for_a_child_ends_with_the_child(answered):
    from utils.capture import live_provider_call as live

    script = "print('E 2');print('ok',end='',flush=True)" if answered else "import time;time.sleep(60)"
    with subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE) as child:
        reader = live._GenerationReader(child.stdout, time.monotonic())
        reader.start()
        try:
            started = time.monotonic()
            reader.wait_ended(child, 30 if answered else 0.1)
            assert time.monotonic() - started < 25
            assert reader.finished is answered
            assert (child.poll() is not None) is answered
            assert reader.output == (b"ok" if answered else None)
        finally:
            child.kill()
            child.wait(timeout=5)
            reader.join(timeout=5)


@pytest.mark.parametrize("status", [429, None], ids=["http_429", "error_event_in_the_stream"])
@pytest.mark.parametrize(("kind", "code", "account"), [
    ("insufficient_quota", "project_spend_limit_exceeded", True),  # as recorded live
    ("insufficient_quota", "a_limit_the_game_does_not_know", True),
    (None, "project_spend_limit_exceeded", True),
    ("tokens", "rate_limit_exceeded", False),
    ("invalid_request_error", "invalid_prompt", False),
])
def test_a_spent_account_is_told_at_the_first_refusal(status, kind, code, account):
    import httpx
    import openai
    from utils.capture import live_provider_call as live
    from utils.provider_errors import classify_provider_error, provider_refusal_line

    request = httpx.Request("POST", "https://fixture.invalid/v1/responses")
    body = {"message": "fixture", "type": kind, "param": None, "code": code}
    cause = (openai.APIError("fixture", request, body=body) if status is None else
             openai.RateLimitError("fixture", response=httpx.Response(status, request=request), body=body))
    wrapped = type("ProviderCallError", (Exception,), {"original_error": cause, "provider": "openai"})()
    envelope = live._primitive_error(wrapped, {"_request_provider": "openai"})
    refusal = classify_provider_error(live.LiveProviderCompletedError("T067", envelope))
    line = provider_refusal_line(refusal, "turn") or ""
    if account:
        assert envelope["disposition"] == "deterministic" and live._quiet_retry_category(envelope) is None
        assert (refusal["category"], refusal["connection_class"]) == ("insufficient_quota", "out_of_quota")
        assert line.startswith("Account problem: your OpenAI account has run out of credit or reached its spending limit.")
    else:
        assert refusal["connection_class"] != "out_of_quota" and "Account problem" not in line
