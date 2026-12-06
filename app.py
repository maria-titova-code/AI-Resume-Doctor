import os, time, secrets, re, hmac, io
from pathlib import Path
import httpx, qrcode
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import FileResponse, Response, JSONResponse
from pydantic import BaseModel, Field
app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
root=Path(__file__).parent
url=(os.getenv('PUBLIC_URL') or os.getenv('RENDER_EXTERNAL_URL') or '').rstrip('/')
key=os.getenv('RESEND_API_KEY',''); sender=os.getenv('EMAIL_FROM',''); bot=os.getenv('TELEGRAM_BOT_TOKEN',''); name=os.getenv('TELEGRAM_BOT_USERNAME','').lstrip('@'); secret=os.getenv('TELEGRAM_WEBHOOK_SECRET','')
emails={x.strip().lower() for x in os.getenv('TEST_EMAIL_ALLOWLIST','').split(',') if x.strip()}; chats={x.strip() for x in os.getenv('TEST_TELEGRAM_CHAT_IDS','').split(',') if x.strip()}; enabled=os.getenv('ENABLE_TEST_CONTACTS')=='true'; email_ok=bool(enabled and key and sender and emails); tg_ok=bool(enabled and bot and name and secret and chats)
sessions={}; limits={}
def fail(n,msg): raise HTTPException(n,msg)
def rate(k,n=5):
    t=time.monotonic(); limits[k]=[x for x in limits.get(k,[]) if x>t-3600]
    if len(limits[k])>=n: fail(429,'Слишком много запросов.')
    limits[k].append(t)
def session(req,create=False):
    t=time.monotonic()
    for k in list(sessions):
        if sessions.get(k,{}).get('expires',0)<t: sessions.pop(k,None)
    k=req.cookies.get('rd_session','')
    if k in sessions: return k,sessions[k]
    if not create: return '',{}
    if len(sessions)>=1000: fail(503,'Сервер занят.')
    k=secrets.token_urlsafe(32); sessions[k]={'expires':t+3600};return k,sessions[k]
def cookie(k,data):
    r=JSONResponse(data);r.set_cookie('rd_session',k,httponly=True,samesite='strict',secure=bool(url),max_age=3600);return r
def sendmail(to,subject,text):
    try:
        r=httpx.post('https://api.resend.com/emails',headers={'Authorization':'Bearer '+key},json={'from':sender,'to':[to],'subject':subject,'text':text},timeout=12);r.raise_for_status()
    except httpx.HTTPError: fail(502,'Почтовый сервис не принял запрос.')
def sendtg(chat,text):
    try:
        r=httpx.post(f'https://api.telegram.org/bot{bot}/sendMessage',json={'chat_id':chat,'text':text[:4000]},timeout=12);r.raise_for_status()
        if not r.json().get('ok'): fail(502,'Telegram не принял сообщение.')
    except httpx.HTTPError: fail(502,'Telegram не принял сообщение.')
@app.middleware('http')
async def guard(req,call_next):
    if req.method=='POST' and req.url.path!='/api/telegram/webhook':
        origin=req.headers.get('origin'); allowed={str(req.base_url).rstrip('/'),url}
        if origin and origin.rstrip('/') not in allowed: return JSONResponse({'detail':'Неверный источник запроса.'},403)
    r=await call_next(req);r.headers['X-Content-Type-Options']='nosniff';r.headers['Referrer-Policy']='no-referrer';r.headers['X-Frame-Options']='DENY'
    if req.url.path.startswith('/api/'):r.headers['Cache-Control']='no-store'
    return r
@app.get('/')
def index():return FileResponse(root/'index.html')
@app.get('/health')
def health():return {'ok':True}
@app.get('/api/status')
def status():return {'email':email_ok,'telegram':tg_ok,'public_url':url,'demo_payment':True}
@app.get('/api/session')
def info(req:Request):return {'channel':session(req)[1].get('channel')}
@app.get('/api/qr')
def qr():
    if not url.startswith('https://'):fail(503,'Публичный адрес не настроен.')
    out=io.BytesIO();qrcode.make(url).save(out,format='PNG');return Response(out.getvalue(),media_type='image/png')
class Email(BaseModel):email:str=Field(max_length=254)
class Code(BaseModel):code:str=Field(max_length=6)
class Report(BaseModel):report:str=Field(min_length=10,max_length=3500)
class Plan(BaseModel):plan:str=Field(max_length=20)
@app.post('/api/email/start')
def email_start(data:Email,req:Request):
    if not email_ok:fail(503,'Email не подключён.')
    address=data.email.strip().lower()
    if address not in emails:fail(403,'Контакт не входит в тестовый список.')
    rate(('email',address),3);k,s=session(req,True);code=f'{secrets.randbelow(1000000):06d}'
    sendmail(address,'AI Resume Doctor: код',f'Ваш тестовый код: {code}. Действует 10 минут.')
    s.update(code=code,pending=address,code_exp=time.monotonic()+600,attempts=0);return cookie(k,{'sent':True})
@app.post('/api/email/verify')
def email_verify(data:Code,req:Request):
    k,s=session(req)
    if not s.get('code') or s.get('code_exp',0)<time.monotonic():fail(400,'Запросите новый код.')
    s['attempts']+=1
    if s['attempts']>5:s.pop('code',None);fail(429,'Запросите новый код.')
    if not hmac.compare_digest(data.code,s['code']):fail(400,'Неверный код.')
    s.update(channel='email',destination=s.pop('pending'));s.pop('code',None);return {'channel':'email'}
@app.post('/api/telegram/start')
def telegram_start(req:Request):
    if not tg_ok:fail(503,'Telegram не подключён.')
    rate(('tg',req.client.host),10);k,s=session(req,True);token=secrets.token_urlsafe(24);s.update(tg_token=token,tg_exp=time.monotonic()+600);s.pop('confirmed',None);return cookie(k,{'url':f'https://t.me/{name}?start={token}'})
@app.post('/api/telegram/verify')
def telegram_verify(req:Request):
    k,s=session(req)
    if not s.get('confirmed'):return {'channel':None}
    s.update(channel='telegram',destination=s.pop('confirmed'));return {'channel':'telegram'}
@app.post('/api/telegram/webhook')
async def webhook(req:Request):
    if not tg_ok or not hmac.compare_digest(req.headers.get('X-Telegram-Bot-Api-Secret-Token',''),secret):fail(403,'Forbidden')
    data=await req.json();m=data.get('message',{});chat=m.get('chat',{});cid=str(chat.get('id',''));text=m.get('text','')
    if chat.get('type')!='private' or cid not in chats:return {'ok':True}
    if text.startswith('/start '):
        token=text.split(maxsplit=1)[1];s=next((s for s in list(sessions.values()) if s.get('tg_token')==token and s.get('tg_exp',0)>time.monotonic() and s['expires']>time.monotonic()),None)
        if s:s['confirmed']=cid;s.pop('tg_token',None)
        sendtg(cid,'Подтверждено. Вернитесь на сайт.' if s else 'Ссылка истекла. Создайте новую.')
    elif text.startswith('/check '):
        parts=text[7:].split('||',1)
        if len(parts)!=2:sendtg(cid,'Формат: /check обезличенное резюме || требования вакансии')
        else:
            a,b=parts;skills=['python','sql','excel','pandas','java','javascript','react','docker','git','linux','c++','postgresql','figma','crm','html','css'];has=lambda t,x:bool(re.search(r'(?<!\w)'+re.escape(x)+r'(?!\w)',t,re.I));wanted=[x for x in skills if has(b,x)];found=[x for x in wanted if has(a,x)];sendtg(cid,('Совпадение: '+str(round(len(found)/len(wanted)*100))+'%\nНайдено: '+', '.join(found)+'\nНе найдено: '+', '.join(x for x in wanted if x not in found) if wanted else 'Нет известных алгоритму навыков.')+'\nТекстовая оценка, не прогноз найма.')
    elif text.startswith('/demo'):sendtg(cid,'Пример: Python и SQL найдены; Excel не указан. Добавляйте только реальные навыки.')
    else:sendtg(cid,'AI Resume Doctor. /demo — пример. /check обезличенное резюме || требования вакансии — базовая проверка. Не отправляйте личные данные.')
    return {'ok':True}
@app.post('/api/report/send')
def deliver(data:Report,req:Request):
    k,s=session(req);dest=s.get('destination');channel=s.get('channel')
    if not dest:fail(401,'Подтвердите контакт.')
    rate(('report',dest))
    if channel=='email' and email_ok and dest in emails:sendmail(dest,'AI Resume Doctor: отчёт',data.report)
    elif channel=='telegram' and tg_ok and dest in chats:sendtg(dest,data.report)
    else:fail(503,'Канал не подключён.')
    return {'sent':True}
@app.post('/api/logout')
def logout(req:Request):
    k,s=session(req);sessions.pop(k,None);r=JSONResponse({'ok':True});r.delete_cookie('rd_session');return r
@app.post('/api/checkout/test')
def checkout(data:Plan):
    plans={'career':199,'pro':449}
    if data.plan not in plans:fail(400,'Неизвестный тариф.')
    return {'mode':'demo','amount':plans[data.plan],'charged':False,'message':'Тариф выбран в тестовом режиме. Деньги не списаны. Платный доступ не активирован.'}
