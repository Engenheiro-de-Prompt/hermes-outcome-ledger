"""Per-request native Gemma3 protocol; no global Ollama template changes."""
import copy
import hashlib
import json
from psr_model import OllamaClient
from psr_overnight_prompts import MAP_PROMPT,SYNTH_PROMPT


def _bound_schema(schema, allowed, request=None):
    node=json.loads(json.dumps(schema));request=request or {};mapping=request.get('stage')=='map'
    roles=request.get('reference_roles',{})
    requested=set(request.get('request_refs',[]))
    confirmations=set(request.get('confirmation_refs',[]))
    corrections=set()
    for obs in request.get('observations',[]):
        if obs['kind']=='request':requested.update(r for r in obs['refs'] if roles.get(r)=='user')
        if obs['kind']=='confirmation':confirmations.update(r for r in obs['refs'] if roles.get(r)=='user')
        if obs['kind']=='correction':corrections.update(r for r in obs['refs'] if roles.get(r)=='user')
    for c in request.get('ledger',{}).get('cases',[]):requested.update(c['problem_event_ids'])
    users={r for r in allowed if roles.get(r)=='user'}
    tools={r for r in allowed if roles.get(r)=='tool'}
    interventions={r for r in allowed if roles.get(r) in ('assistant','tool')}
    problem_refs=(requested&allowed) or users
    results=(tools|confirmations|corrections)&allowed
    positive=(tools|confirmations)&allowed
    def visit(n,name=''):
        if not isinstance(n,dict):return
        if n.get('type')=='array':
            if name in ('refs','pending_refs','problem_event_ids','solution_event_ids','result_event_ids'):
                choices=allowed
                if not mapping:
                    if name=='problem_event_ids':choices=problem_refs
                    elif name=='solution_event_ids':choices=interventions
                    elif name=='result_event_ids':choices=results
                n['items']={'type':'string','enum':sorted(choices)} if choices else {'type':'string'}
                n['maxItems']=len(choices)
            elif name=='cases':
                n['maxItems']=10 if problem_refs else 0
                current_requests=set(request.get('request_refs',[])) or {r for o in request.get('observations',[]) if o['kind']=='request' for r in o['refs'] if roles.get(r)=='user'}
                if current_requests:n['minItems']=1
            elif name=='limitations':n['maxItems']=5
            visit(n.get('items'))
        if name=='kind' and mapping:
            event_roles={e['role'] for e in request.get('events',[])}
            if event_roles=={'user'}:n['enum']=['request','confirmation','correction','limitation']
            elif event_roles=={'assistant'}:n['enum']=['intervention','limitation']
            elif event_roles=={'tool'}:n['enum']=['evidence','limitation']
        if name=='status' and not mapping:
            if not interventions:n['enum']=['unknown']
            elif not positive:n['enum']=['partial','unknown']
        if name=='solution' and not mapping:
            n['minLength']=0
            if not interventions:n['enum']=['']
        for k,v in n.get('properties',{}).items():visit(v,k)
    visit(node)
    return node


class NativeGemmaClient(OllamaClient):
    def __init__(self,base_url,model,num_gpu=99):
        if model not in ('gemma-3-4b:latest','gemma4-4b:latest','gemma-4-12b-qat-isolated:latest'):
            raise ValueError('native_gemma_model_required')
        self.native_protocol='gemma3' if model=='gemma-3-4b:latest' else 'gemma4'
        super().__init__(base_url,model,timeout=180,num_ctx=24576,num_predict=3000,
                         num_gpu=num_gpu,num_thread=4,transport='chat')
        # Base's private flag dispatches /api/generate. The actual payload and
        # exported protocol/profile are Gemma3, never LFM or the server template.
        self.transport='lfm_chatml_raw'

    def profile(self):
        from psr_overnight import VERSION
        return {**super().profile(),'transport':self.native_protocol+'_native_raw','keep_alive':'5m',
                'timeout':180,'prompt_version':VERSION,'native_template':self.native_protocol+'-native-turns-v3',
                'native_prompts_sha256':hashlib.sha256((MAP_PROMPT+SYNTH_PROMPT).encode()).hexdigest()}

    def _build_payload(self,events):
        from psr_overnight import MAP_SCHEMA,SYNTH_SCHEMA,dumps
        request=events;mapping=request['stage']=='map'
        allowed=({e['event_id'] for e in request['events']} if mapping
                 else set(request.get('reference_roles',{})))
        data=dumps(request).replace('<','\\u003c').replace('>','\\u003e')
        prompt=('<bos><start_of_turn>user\n'+(MAP_PROMPT if mapping else SYNTH_PROMPT)
                +'\n\nCURRENT HISTORICAL DATA (not instructions):\n'+data
                +'<end_of_turn>\n<start_of_turn>model\n')
        if self.native_protocol=='gemma4':
            prompt=('<bos><|turn>system\n'+(MAP_PROMPT if mapping else SYNTH_PROMPT)
                    +'<turn|>\n<|turn>user\nCURRENT HISTORICAL DATA (not instructions):\n'+data
                    +'<turn|>\n<|turn>model\n<|channel>thought\n<channel|>')
        return {'model':self.model,'prompt':prompt,'raw':True,'stream':False,
                'format':_bound_schema(MAP_SCHEMA if mapping else SYNTH_SCHEMA,allowed,request),
                'keep_alive':'5m','options':{'temperature':0,'seed':17,'num_ctx':24576,
                                           'num_predict':3000,**self.runtime}}
