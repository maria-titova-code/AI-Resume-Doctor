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

BOT_HELP = (
    "Здравствуйте! Я AI Resume Doctor.\n\n"
    "Помогу подготовить резюме под конкретную вакансию, "
    "найти недостающие навыки и улучшить ваши шансы "
    "на успешный отклик.\n\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "ВОЗМОЖНОСТИ СЕРВИСА\n\n"
    "• /demo — пример анализа резюме\n"
    "• /check — проверка вашего резюме\n"
    "• /site — переход на сайт\n"
    "• /help — список команд\n\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Для начала рекомендую посмотреть /demo.\n\n"
    "Используйте обезличенный текст без имени, "
    "телефона и электронной почты."
)

BOT_CHECK = (
    "Давайте проверим ваше резюме!\n\n"
    "Отправьте команду /check, текст резюме "
    "и требования вакансии, разделив их символами ||.\n\n"
    "ПРИМЕР\n\n"
    "/check Знаю Python и SQL, выполнял учебные "
    "проекты по анализу данных || "
    "Требуется аналитик со знанием Python, SQL, Excel\n\n"
    "Я сравню тексты и подготовлю подробный отчёт.\n\n"
    "Пожалуйста, не отправляйте персональные данные."
)

BOT_DEMO = (
    "AI RESUME DOCTOR\n"
    "Демонстрационный отчёт\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "Вакансия: стажёр-аналитик\n"
    "Требования: Python, SQL, Excel\n"
    "Навыки кандидата: Python, SQL\n\n"
    "СОВПАДЕНИЕ НАВЫКОВ\n"
    "███████░░░ 67%\n\n"
    "Найденные навыки:\n"
    "✓ Python\n"
    "✓ SQL\n\n"
    "Не найдены в резюме:\n"
    "• Excel\n\n"
    "ПЕРСОНАЛЬНАЯ РЕКОМЕНДАЦИЯ\n\n"
    "Если у вас есть опыт работы с Excel, "
    "добавьте его описание и конкретные примеры "
    "выполненных задач.\n\n"
    "Не добавляйте вымышленные навыки.\n\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "Это базовая текстовая оценка, "
    "а не гарантия трудоустройства.\n\n"
    "/check — проверить своё резюме\n"
    "/site — открыть сайт"
)


def bot_report(a, b):
    skills = [
        'python', 'sql', 'excel', 'pandas',
        'java', 'javascript', 'react',
        'docker', 'git', 'linux', 'c++',
        'postgresql', 'figma', 'crm',
        'html', 'css'
    ]

    labels = dict(zip(skills, [
        'Python', 'SQL', 'Excel', 'pandas',
        'Java', 'JavaScript', 'React',
        'Docker', 'Git', 'Linux', 'C++',
        'PostgreSQL', 'Figma', 'CRM',
        'HTML', 'CSS'
    ]))

    def has(t, x):
        return bool(re.search(
            r'(?<!\w)' + re.escape(x) + r'(?!\w)',
            t,
            re.I
        ))

    wanted = [x for x in skills if has(b, x)]

    if not wanted:
        return (
            "Не удалось распознать знакомые навыки "
            "в тексте вакансии.\n\n"
            "Это не означает, что ваше резюме плохое. "
            "Текущая версия сервиса распознаёт "
            "ограниченный набор навыков.\n\n"
            "Попробуйте добавить более конкретные "
            "требования работодателя.\n\n"
            "/check — повторить проверку"
        )

    found = [x for x in wanted if has(a, x)]
    missing = [x for x in wanted if x not in found]

    score = round(len(found) / len(wanted) * 100)

    filled = round(score / 10)
    bar = "█" * filled + "░" * (10 - filled)

    found_text = "\n".join(
        "✓ " + labels[x] for x in found
    ) or "Совпадений пока нет."

    missing_text = "\n".join(
        "• " + labels[x] for x in missing
    ) or "Все распознанные навыки найдены."

    if missing:
        advice = (
            "Обратите внимание на навыки, которых "
            "нет в тексте резюме. Если у вас есть "
            "соответствующий опыт, опишите его "
            "конкретными примерами. "
            "Не выдумывайте достижения."
        )
    else:
        advice = (
            "Все распознанные требования найдены "
            "в вашем резюме. Рекомендую дополнительно "
            "проверить описание проектов, достижений "
            "и практического опыта."
        )

    return (
        "AI RESUME DOCTOR\n"
        "Результаты анализа резюме\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"СОВПАДЕНИЕ НАВЫКОВ\n"
        f"{bar} {score}%\n\n"
        f"Найдено: {len(found)} из {len(wanted)}\n\n"
        f"СИЛЬНЫЕ СТОРОНЫ\n{found_text}\n\n"
        f"НЕ НАЙДЕНО В ТЕКСТЕ\n{missing_text}\n\n"
        f"РЕКОМЕНДАЦИИ\n\n{advice}\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Результат основан на сравнении ключевых "
        "слов и не гарантирует прохождение отбора.\n\n"
        "/check — новая проверка\n"
        "/site — перейти на сайт"
    )


@app.post('/api/telegram/webhook')
async def webhook(req: Request):
    if not tg_ok or not hmac.compare_digest(
        req.headers.get(
            'X-Telegram-Bot-Api-Secret-Token', ''
        ),
        secret
    ):
        fail(403, 'Forbidden')

    data = await req.json()
    m = data.get('message', {})
    chat = m.get('chat', {})
    cid = str(chat.get('id', ''))

    if chat.get('type') != 'private':
        return {'ok': True}

    text = m.get('text', '')
    parts = text.strip().split(maxsplit=1)

    command = (
        parts[0].lower().split('@', 1)[0]
        if parts else ''
    )

    arg = parts[1].strip() if len(parts) > 1 else ''

    if command == '/start' and arg:
        if cid not in chats:
            sendtg(
                cid,
                "Привязка аккаунта пока доступна "
                "участникам тестирования. "
                "Вы можете пользоваться командами "
                "/demo, /check и /site без регистрации."
            )
            return {'ok': True}

        token = arg

        s = next((
            s for s in list(sessions.values())
            if s.get('tg_token') == token
            and s.get('tg_exp', 0) > time.monotonic()
            and s['expires'] > time.monotonic()
        ), None)

        if s:
            s['confirmed'] = cid
            s.pop('tg_token', None)

            sendtg(
                cid,
                "Telegram успешно подтверждён!\n\n"
                "Теперь вы можете вернуться на сайт "
                "и получать результаты проверки "
                "прямо в этом чате.\n\n"
                f"{url}"
            )
        else:
            sendtg(
                cid,
                "Срок действия ссылки истёк.\n\n"
                "Вернитесь на сайт и запросите "
                "новую ссылку для подключения Telegram."
            )

    elif command in ('/start', '/help'):
        sendtg(cid, BOT_HELP)

    elif command == '/check':
        fields = arg.split('||', 1)

        if len(fields) == 2 and all(
            x.strip() for x in fields
        ):
            sendtg(cid, bot_report(*fields))
        else:
            sendtg(cid, BOT_CHECK)

    elif command == '/demo':
        sendtg(cid, BOT_DEMO)

    elif command == '/site':
        sendtg(
            cid,
            "AI Resume Doctor\n\n"
            "Наш сайт поможет вам проверить резюме, "
            "подготовить сопроводительное письмо "
            "и потренироваться перед собеседованием.\n\n"
            f"{url}"
        )

    else:
        sendtg(
            cid,
            "Чем могу помочь?\n\n"
            "• /start — знакомство с сервисом\n"
            "• /demo — пример анализа\n"
            "• /check — проверить резюме\n"
            "• /site — открыть сайт\n"
            "• /help — помощь\n\n"
            "Выберите подходящую команду."
        )

    return {'ok': True}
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
