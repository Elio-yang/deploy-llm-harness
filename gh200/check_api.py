#!/usr/bin/python3
"""Check UI, slots, xhigh, and three offline mock tool exchanges."""
from bench import call, gpu_check, MODEL
import gzip, json, http.client, secrets, re, traceback, sys
from urllib.parse import urljoin

fn='lookup_ticket'
schema={'type':'object','properties':{'ticket':{'type':'string'}},'required':['ticket'],'additionalProperties':False}
desc='Return the access code for a synthetic test ticket.'
prompt='Use lookup_ticket once with ticket "T7". Reply with only the exact code returned by the tool. Do not guess.'
user=dict(role='user',content=prompt)
tool=dict(name=fn,description=desc,parameters=schema)
def check_api(kind):
    marker='TEST-'+secrets.token_hex(5).upper()
    payload=dict(model=MODEL,temperature=0)
    def send():
        return call('/v1/'+kind,payload)
    if kind=='chat/completions':
        payload.update(messages=[user],tools=[dict(type='function',function=tool)],max_tokens=768)
        msg=send()['choices'][0]['message']
        item,=msg['tool_calls']
        args=json.loads(item['function']['arguments'])
        name=item['function']['name']
        payload['messages']+=[msg,dict(role='tool',tool_call_id=item['id'],content=marker)]
        def answer(): return send()['choices'][0]['message']['content']
    elif kind=='responses':
        payload.update(input=[user],tools=[dict(type='function',**tool)],max_output_tokens=768)
        items=send()['output']
        item,=[o for o in items if o['type']=='function_call']
        args=json.loads(item['arguments'])
        name=item['name']
        payload['input']+=[item,dict(type='function_call_output',call_id=item['call_id'],output=marker)]
        def answer(): return ''.join(c['text'] for o in send()['output'] if o['type']=='message' for c in o['content'] if c['type']=='output_text')
    else:
        payload.update(messages=[user],max_tokens=768,tools=[dict(name=fn,description=desc,input_schema=schema)])
        parts=send()['content']
        item,=[o for o in parts if o['type']=='tool_use']
        args=item['input']
        name=item['name']
        payload['messages']+=[dict(role='assistant',content=parts),dict(role='user',content=[dict(type='tool_result',tool_use_id=item['id'],content=marker)])]
        def answer(): return ''.join(p['text'] for p in send()['content'] if p['type']=='text')
    assert name==fn and args=={'ticket':'T7'},(kind,name,args)
    assert answer().strip()==marker,kind
    print(kind,'PASS',name,args,'random result echoed',flush=True)

def ui(path):
    conn=http.client.HTTPConnection('127.0.0.1',8080,timeout=10)
    conn.request('GET',path,headers={'Host':'127.0.0.1:18080','Accept-Encoding':'gzip'})
    r=conn.getresponse()
    body=r.read()
    if r.getheader('Content-Encoding')=='gzip': body=gzip.decompress(body)
    print(path,r.status,r.getheader('Content-Type'),len(body))
    assert r.status==200 and len(body)>100
    return body

def main():
    pid=int(sys.argv[1])
    gpu_check(pid)
    data=ui('/').decode()
    assert '<html' in data.lower()
    js=re.findall(r'(?:src|href)=["\x27]([^"\x27]+\.js)["\x27]',data)
    if js: ui(urljoin('/',js[0]))
    conn=http.client.HTTPConnection('127.0.0.1',8080,timeout=10)
    conn.request('GET','/tools')
    tools=conn.getresponse()
    print('GET /tools',tools.status)
    assert tools.status==403
    conn.close()
    props=call('/props')
    print({k:props.get(k) for k in ['model_alias','total_slots','build_info','ui','cors_proxy_enabled']})
    assert props['model_alias']==MODEL and props['total_slots']==2
    assert [s['n_ctx'] for s in call('/slots')]==[1048576]*2
    assert MODEL in [o['id'] for o in call('/v1/models')['data']]
    def template(**kw):return call('/apply-template',dict(messages=[user],**kw))['prompt']
    default=template()
    print('default equals xhigh:',default==template(reasoning_effort='xhigh'),'differs from off:',default!=template(reasoning_effort='off'))
    assert default==template(reasoning_effort='xhigh') and default!=template(reasoning_effort='off')
    assert props['ui'] and not props['cors_proxy_enabled']
    ok=True
    for kind in ['chat/completions','responses','messages']:
        gpu_check(pid)
        try: check_api(kind)
        except Exception:
            ok=False
            traceback.print_exc()
    sys.exit(0 if ok else 1)
if __name__=='__main__':main()
