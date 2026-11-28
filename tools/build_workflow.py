"""Собирает n8n/workflow.json — прототип «Маркетинг в чате» для MAX."""
import json, uuid, pathlib

OUT = pathlib.Path(__file__).resolve().parent.parent / 'n8n' / 'workflow.json'
HOOK_PATH = 'max-hook'          # секрет — в заголовке X-Max-Bot-Api-Secret, путь можно не прятать
CRED = {'postgres': {'id': 'mvcPostgres01', 'name': 'MVC Postgres'}}
BASE = "={{ $env.MAX_API_BASE || 'https://platform-api2.max.ru' }}"
AUTH = [('Authorization', '={{ $env.MAX_BOT_TOKEN }}')]

nodes, conns = [], {}

def node(name, type_, ver, params, pos, **extra):
    n = {'id': str(uuid.uuid4()), 'name': name, 'type': type_, 'typeVersion': ver,
         'position': pos, 'parameters': params}
    n.update(extra); nodes.append(n); return name

def link(a, b, out=0):
    m = conns.setdefault(a, {'main': []})['main']
    while len(m) <= out: m.append([])
    m[out].append({'node': b, 'type': 'main', 'index': 0})

def code(name, js, pos):
    return node(name, 'n8n-nodes-base.code', 2, {'jsCode': js}, pos)

def switch(name, n_out, expr, pos):
    return node(name, 'n8n-nodes-base.switch', 3.2,
                {'mode': 'expression', 'numberOutputs': n_out, 'output': expr}, pos)

def guard(after, name, pos):
    switch(name, 2, "={{ $json.post_id ? 0 : 1 }}", pos); link(after, name); return name

def pg(name, query, params_expr, pos, **extra):
    return node(name, 'n8n-nodes-base.postgres', 2.6, {
        'operation': 'executeQuery', 'query': query,
        'options': {'queryReplacement': params_expr}}, pos, credentials=CRED, **extra)

def http(name, method, url, body_expr, pos, headers=(), insecure=True, **extra):
    p = {'method': method, 'url': url, 'options': {}}
    if body_expr is not None:
        p.update({'sendBody': True, 'specifyBody': 'json', 'jsonBody': body_expr})
    if headers:
        p['sendHeaders'] = True
        p['headerParameters'] = {'parameters': [{'name': k, 'value': v} for k, v in headers]}
    if insecure:
        p['options']['allowUnauthorizedCerts'] = True   # сертификат Минцифры
    return node(name, 'n8n-nodes-base.httpRequest', 4.2, p, pos, **extra)

def mx(name, method, path, body_expr, pos, **extra):
    """Запрос к MAX Bot API. path — продолжение выражения, например '/messages?user_id={{ $json.user_id }}'."""
    return http(name, method, BASE + path, body_expr, pos, headers=AUTH, **extra)

def say(name, user_expr, text_expr, pos, **extra):
    return mx(name, 'POST', '/messages?user_id={{ ' + user_expr + ' }}',
              '={{ JSON.stringify({ text: ' + text_expr + ' }) }}', pos, **extra)

def edit(name, mid_expr, text_expr, pos):
    return mx(name, 'PUT', '/messages?message_id={{ encodeURIComponent(' + mid_expr + ') }}',
              '={{ JSON.stringify({ text: ' + text_expr + ', attachments: [] }) }}', pos)

# ---------------- вход ----------------
node('MAX', 'n8n-nodes-base.webhook', 2, {
    'httpMethod': 'POST', 'path': HOOK_PATH, 'responseMode': 'onReceived', 'options': {}},
    [0, 400], webhookId=str(uuid.uuid4()))

code('Разобрать апдейт', r"""
const secret = String($env.MAX_WEBHOOK_SECRET || '');
const salonId = Number($env.SALON_ID || 1);
return $input.all().map((it, i) => {
  const h = it.json.headers || {};
  const u = it.json.body || {};
  const r = { kind: 'skip', salon_id: salonId, update_type: u.update_type };
  const out = () => ({ json: r, pairedItem: { item: i } });
  if (secret && h['x-max-bot-api-secret'] !== secret) return out();   // чужой запрос
  const t = u.update_type;
  if (t === 'bot_started') {
    r.kind = 'start';
    r.user_id = String(u.user?.user_id ?? '');
  } else if (t === 'message_created') {
    const m = u.message || {};
    if (m.recipient?.chat_type && m.recipient.chat_type !== 'dialog') return out(); // сообщения в каналах/группах не трогаем
    r.user_id = String(m.sender?.user_id ?? '');
    const text = String(m.body?.text || '').trim();
    const img = (m.body?.attachments || []).find(a => a.type === 'image');
    r.photo_token = img?.payload?.token || null;
    if (/^\/start\b/.test(text)) r.kind = 'start';
    else if (!text && !r.photo_token) r.kind = 'empty';
    else {
      r.kind = 'new';
      r.text = text || 'Описания нет, только фото букета. Напиши короткий пост о букете дня, не придумывая состав и цену.';
    }
  } else if (t === 'message_callback') {
    const c = u.callback || {};
    r.user_id = String(c.user?.user_id ?? '');
    r.callback_id = c.callback_id;
    r.message_id = u.message?.body?.mid || null;
    const [action, id, idx] = String(c.payload || '').split(':');
    r.kind = 'callback'; r.action = action; r.post_id = Number(id); r.idx = Number(idx || 0);
  } else if (t === 'bot_added') {
    r.kind = 'bot_added';
    r.user_id = String(u.user?.user_id ?? '');
    r.chat_id = String(u.chat_id ?? '');
    r.is_channel = !!u.is_channel;
  }
  if (!r.user_id) r.kind = 'skip';
  return out();
});
""", [220, 400])
link('MAX', 'Разобрать апдейт')

switch('Есть что делать?', 2, "={{ $json.kind === 'skip' ? 1 : 0 }}", [440, 400])
link('Разобрать апдейт', 'Есть что делать?')

# Первый, кто напишет боту, становится владельцем салона в прототипе.
pg('Доступ', """WITH s AS (SELECT * FROM salons WHERE id = ($1::jsonb->>'salon_id')::bigint),
claim AS (
  UPDATE salons SET owner_chat_ids = ARRAY[$1::jsonb->>'user_id']
  WHERE id = ($1::jsonb->>'salon_id')::bigint AND cardinality(owner_chat_ids) = 0
  RETURNING 1)
SELECT (($1::jsonb->>'user_id') = ANY(s.owner_chat_ids) OR EXISTS (SELECT 1 FROM claim)) AS allowed,
       EXISTS (SELECT 1 FROM claim) AS claimed
FROM s;""", "={{ JSON.stringify({ salon_id: $json.salon_id, user_id: $json.user_id }) }}", [660, 400])
link('Есть что делать?', 'Доступ', 0)

code('Учесть доступ', r"""
return $input.all().map((it, i) => {
  const src = $('Разобрать апдейт').itemMatching(i).json;
  const r = { ...src, allowed: !!it.json.allowed, claimed: !!it.json.claimed };
  if (!r.allowed) r.kind = 'denied';
  return { json: r, pairedItem: { item: i } };
});
""", [880, 400])
link('Доступ', 'Учесть доступ')

switch('Тип', 7, "={{ ({start:0, empty:1, denied:2, new:3, callback:4, bot_added:5})[$json.kind] ?? 6 }}", [1100, 400])
link('Учесть доступ', 'Тип')

say('Привет', '$json.user_id', """($json.claimed
  ? 'Готово, вы владелец этого бота. Теперь добавьте бота администратором в канал салона — я сам его запомню. Потом присылайте фото букета с подписью.'
  : 'Здравствуйте! Пришлите фото букета с подписью или просто текст: что за букет, повод, цена. Я напишу 3 варианта поста, вы выберете один — и он выйдет в канал.')""",
    [1380, 0])
link('Тип', 'Привет', 0)
say('Подсказка', '$json.user_id', "'Пришлите фото букета с подписью или текст — из этого я сделаю пост.'", [1380, 120])
link('Тип', 'Подсказка', 1)
say('Нет доступа', '$json.user_id', "'Нет доступа: у этого бота уже есть владелец. Ваш id: ' + $json.user_id", [1380, 240])
link('Тип', 'Нет доступа', 2)

# ---------------- новый черновик ----------------
say('Принял', '$json.user_id', "'Принял, пишу 3 варианта…'", [1380, 360])
link('Тип', 'Принял', 3)
pg('Создать черновик', """INSERT INTO posts (salon_id, source_text, photo_file_id, review_chat_id)
SELECT (p->>'salon_id')::bigint, p->>'text', p->>'photo', p->>'user_id'
FROM (SELECT $1::jsonb AS p) x
RETURNING id AS post_id;""",
   "={{ JSON.stringify({ salon_id: $json.salon_id, text: $json.text, photo: $json.photo_token, user_id: $json.user_id }) }}",
   [1380, 480])
link('Тип', 'Создать черновик', 3)

# ---------------- канал ----------------
pg('Запомнить канал', """UPDATE salons SET max_channel_id = x.p->>'chat_id'
FROM (SELECT $1::jsonb AS p) x
WHERE salons.id = (x.p->>'salon_id')::bigint
RETURNING salons.id;""",
   "={{ JSON.stringify({ salon_id: $json.salon_id, chat_id: $json.chat_id }) }}", [1380, 1300])
link('Тип', 'Запомнить канал', 5)
say('Сообщить: канал подключён', "$('Учесть доступ').item.json.user_id",
    "'Канал подключён ✅ Теперь присылайте фото букета с подписью — пост выйдет туда.'", [1620, 1300])
link('Запомнить канал', 'Сообщить: канал подключён')

# ---------------- кнопки ----------------
mx('Ответ на кнопку', 'POST', '/answers?callback_id={{ encodeURIComponent($json.callback_id) }}',
   "={{ JSON.stringify({ notification: 'Принято' }) }}", [1380, 640])
link('Тип', 'Ответ на кнопку', 4)
switch('Действие', 4, "={{ ({pick:0, redo:1, cancel:2})[$json.action] ?? 3 }}", [1380, 800])
link('Тип', 'Действие', 4)

BTN = "={{ JSON.stringify({ post_id: $json.post_id, idx: $json.idx, message_id: $json.message_id }) }}"

pg('Одобрить', """UPDATE posts SET status = 'approved',
       chosen_index = (x.p->>'idx')::int,
       final_text = posts.variants->>((x.p->>'idx')::int)
FROM (SELECT $1::jsonb AS p) x, salons s
WHERE posts.id = (x.p->>'post_id')::bigint AND posts.status = 'drafted' AND s.id = posts.salon_id
RETURNING posts.id AS post_id, posts.final_text, posts.photo_file_id, posts.review_chat_id, posts.chosen_index,
          s.max_channel_id AS channel_id, (x.p->>'message_id') AS message_id;""", BTN, [1620, 700])
link('Действие', 'Одобрить', 0)
guard('Одобрить', 'Есть пост?', [1840, 700])
switch('Есть канал?', 2, "={{ $json.channel_id ? 0 : 1 }}", [2060, 700])
link('Есть пост?', 'Есть канал?')

pg('Вернуть в черновики', """UPDATE posts SET status = 'drafted'
FROM (SELECT $1::jsonb AS p) x WHERE posts.id = (x.p->>'post_id')::bigint
RETURNING posts.id AS post_id, posts.review_chat_id;""",
   "={{ JSON.stringify({ post_id: $json.post_id }) }}", [2280, 860])
link('Есть канал?', 'Вернуть в черновики', 1)
say('Сообщить: нет канала', '$json.review_chat_id',
    "'Бот ещё не добавлен в канал. Добавьте его администратором в канал салона и нажмите вариант ещё раз.'", [2500, 860])
link('Вернуть в черновики', 'Сообщить: нет канала')

mx('Опубликовать в канал', 'POST', '/messages?chat_id={{ $json.channel_id }}',
   """={{ JSON.stringify($json.photo_file_id
  ? { text: $json.final_text, attachments: [ { type: 'image', payload: { token: $json.photo_file_id } } ] }
  : { text: $json.final_text }) }}""",
   [2280, 640], retryOnFail=True, maxTries=5, waitBetweenTries=5000, onError='continueErrorOutput')
link('Есть канал?', 'Опубликовать в канал', 0)

pg('Отметить опубликовано', """UPDATE posts SET status = 'published',
       published = posts.published || jsonb_build_object('max', x.p->'mid'), error = NULL
FROM (SELECT $1::jsonb AS p) x
WHERE posts.id = (x.p->>'post_id')::bigint
RETURNING posts.id AS post_id, posts.review_chat_id, posts.chosen_index, (x.p->>'message_id') AS message_id;""",
   "={{ JSON.stringify({ post_id: $('Одобрить').item.json.post_id, message_id: $('Одобрить').item.json.message_id, mid: $json.message?.body?.mid ?? null }) }}",
   [2500, 580])
link('Опубликовать в канал', 'Отметить опубликовано', 0)
edit('Сообщить: опубликовано', '$json.message_id',
     "'✅ Черновик #' + $json.post_id + ' опубликован (вариант ' + ($json.chosen_index + 1) + ').'", [2720, 580])
link('Отметить опубликовано', 'Сообщить: опубликовано')

pg('Ошибка публикации', """UPDATE posts SET status = 'failed', error = x.p->>'error'
FROM (SELECT $1::jsonb AS p) x
WHERE posts.id = (x.p->>'post_id')::bigint
RETURNING posts.id AS post_id, posts.review_chat_id, posts.error;""",
   "={{ JSON.stringify({ post_id: $('Одобрить').item.json.post_id, error: String($json.error?.message || JSON.stringify($json.error || $json)).slice(0, 500) }) }}",
   [2500, 720])
link('Опубликовать в канал', 'Ошибка публикации', 1)
mx('Сообщить: ошибка', 'POST', '/messages?user_id={{ $json.review_chat_id }}',
   """={{ JSON.stringify({ text: '❌ Не удалось опубликовать черновик #' + $json.post_id + ': ' + $json.error + '\\nПроверьте, что бот — администратор канала.',
  attachments: [ { type: 'inline_keyboard', payload: { buttons: [[ { type: 'callback', text: '🔁 Переписать и попробовать снова', payload: 'redo:' + $json.post_id } ]] } } ] }) }}""",
   [2720, 720])
link('Ошибка публикации', 'Сообщить: ошибка')

pg('На переписывание', """UPDATE posts SET status = 'new'
FROM (SELECT $1::jsonb AS p) x
WHERE posts.id = (x.p->>'post_id')::bigint AND posts.status IN ('new','drafted','failed')
RETURNING posts.id AS post_id;""", BTN, [1620, 900])
link('Действие', 'На переписывание', 1)
guard('На переписывание', 'Есть пост? (переписать)', [1840, 900])
edit('Сообщить: переписываю', "$('Действие').item.json.message_id",
     "'✍️ Переписываю черновик #' + $json.post_id + '…'", [2060, 980])
link('Есть пост? (переписать)', 'Сообщить: переписываю')

pg('Отменить', """UPDATE posts SET status = 'rejected'
FROM (SELECT $1::jsonb AS p) x
WHERE posts.id = (x.p->>'post_id')::bigint AND posts.status IN ('new','drafted','failed')
RETURNING posts.id AS post_id, posts.review_chat_id, (x.p->>'message_id') AS message_id;""", BTN, [1620, 1100])
link('Действие', 'Отменить', 2)
guard('Отменить', 'Есть пост? (отмена)', [1840, 1100])
edit('Сообщить: отменено', '$json.message_id', "'🚫 Черновик #' + $json.post_id + ' отменён.'", [2060, 1100])
link('Есть пост? (отмена)', 'Сообщить: отменено')

# ---------------- генерация ----------------
guard('Создать черновик', 'Есть пост? (новый)', [1620, 480])
pg('Данные поста', """SELECT p.id AS post_id, p.source_text, p.review_chat_id, s.style_prompt
FROM posts p JOIN salons s ON s.id = p.salon_id
WHERE p.id = ($1::jsonb->>'post_id')::bigint;""",
   "={{ JSON.stringify({ post_id: $json.post_id }) }}", [2060, 400])
link('Есть пост? (новый)', 'Данные поста')
link('Есть пост? (переписать)', 'Данные поста')

code('RqUID', r"""
const uuid = () => 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
  const r = Math.random() * 16 | 0; return (c === 'x' ? r : (r & 0x3 | 0x8)).toString(16);
});
return $input.all().map((it, i) => ({ json: { ...it.json, rquid: uuid() }, pairedItem: { item: i } }));
""", [2280, 400])
link('Данные поста', 'RqUID')

node('GigaChat: токен', 'n8n-nodes-base.httpRequest', 4.2, {
    'method': 'POST', 'url': "={{ $env.GIGACHAT_OAUTH_URL || 'https://ngw.devices.sberbank.ru:9443/api/v2/oauth' }}",
    'sendHeaders': True, 'headerParameters': {'parameters': [
        {'name': 'Authorization', 'value': '=Basic {{ $env.GIGACHAT_AUTH_KEY }}'},
        {'name': 'RqUID', 'value': '={{ $json.rquid }}'},
        {'name': 'Accept', 'value': 'application/json'}]},
    'sendBody': True, 'contentType': 'form-urlencoded',
    'bodyParameters': {'parameters': [{'name': 'scope', 'value': "={{ $env.GIGACHAT_SCOPE || 'GIGACHAT_API_PERS' }}"}]},
    'options': {'allowUnauthorizedCerts': True}},
    [2500, 400], retryOnFail=True, maxTries=3, waitBetweenTries=3000, onError='continueErrorOutput')
link('RqUID', 'GigaChat: токен')

http('GigaChat: варианты', 'POST', "={{ $env.GIGACHAT_API_URL || 'https://gigachat.devices.sberbank.ru/api/v1' }}/chat/completions",
   """={{ JSON.stringify({
  model: 'GigaChat',
  temperature: 0.8,
  max_tokens: 1500,
  messages: [
    { role: 'system', content: $('RqUID').item.json.style_prompt + '\\n\\nЗадача: напиши ровно 3 разных варианта поста. Раздели варианты отдельной строкой ===. Не пиши заголовков вроде «Вариант 1» и не добавляй пояснений.' },
    { role: 'user', content: 'Что прислал салон: ' + $('RqUID').item.json.source_text }
  ]
}) }}""", [2720, 400],
   headers=[('Authorization', '=Bearer {{ $json.access_token }}'), ('Accept', 'application/json')],
   retryOnFail=True, maxTries=3, waitBetweenTries=3000, onError='continueErrorOutput')
link('GigaChat: токен', 'GigaChat: варианты', 0)

code('Разобрать варианты', r"""
return $input.all().map((it, i) => {
  const src = $('RqUID').itemMatching(i).json;
  const content = String(it.json.choices?.[0]?.message?.content || '');
  let variants = content.split(/\n?\s*={3,}\s*\n?/)
    .map(v => v.replace(/^\s*(вариант\s*\d+\s*[:.)\-—]?|\d\s*[).:])\s*/i, '').trim())
    .filter(v => v.length > 0)
    .slice(0, 3);
  if (!variants.length) variants = ['(GigaChat вернул пустой ответ — нажмите «Переписать»)'];
  return { json: { post_id: src.post_id, review_chat_id: src.review_chat_id, variants }, pairedItem: { item: i } };
});
""", [2940, 400])
link('GigaChat: варианты', 'Разобрать варианты', 0)

pg('Сохранить варианты', """UPDATE posts SET variants = x.p->'variants', status = 'drafted', error = NULL
FROM (SELECT $1::jsonb AS p) x
WHERE posts.id = (x.p->>'post_id')::bigint
RETURNING posts.id AS post_id, posts.review_chat_id, posts.variants;""",
   "={{ JSON.stringify({ post_id: $json.post_id, variants: $json.variants }) }}", [3160, 400])
link('Разобрать варианты', 'Сохранить варианты')

mx('На одобрение', 'POST', '/messages?user_id={{ $json.review_chat_id }}', """={{ (() => {
  const v = Array.isArray($json.variants) ? $json.variants : JSON.parse($json.variants);
  const id = $json.post_id;
  const text = ('Черновик #' + id + '\\n\\n' + v.map((t, i) => (i + 1) + ') ' + t).join('\\n\\n') + '\\n\\nКакой публикуем?').slice(0, 3900);
  return JSON.stringify({
    text,
    attachments: [ { type: 'inline_keyboard', payload: { buttons: [
      v.map((t, i) => ({ type: 'callback', text: 'Вариант ' + (i + 1), payload: 'pick:' + id + ':' + i })),
      [ { type: 'callback', text: '✍️ Переписать', payload: 'redo:' + id }, { type: 'callback', text: '🚫 Отменить', payload: 'cancel:' + id } ]
    ] } } ]
  });
})() }}""", [3380, 400])
link('Сохранить варианты', 'На одобрение')

mx('Сообщить: ИИ недоступен', 'POST', "/messages?user_id={{ $('RqUID').item.json.review_chat_id }}",
   """={{ JSON.stringify({ text: '⚠️ GigaChat не ответил для черновика #' + $('RqUID').item.json.post_id + '. Проверьте ключ GigaChat. Ошибка: ' + String($json.error?.message || '').slice(0, 300),
  attachments: [ { type: 'inline_keyboard', payload: { buttons: [[ { type: 'callback', text: '🔁 Попробовать снова', payload: 'redo:' + $('RqUID').item.json.post_id } ]] } } ] }) }}""",
   [2940, 620])
link('GigaChat: токен', 'Сообщить: ИИ недоступен', 1)
link('GigaChat: варианты', 'Сообщить: ИИ недоступен', 1)

wf = {'id': 'mvcPrototype01', 'name': 'Маркетинг в чате — прототип (MAX → GigaChat → канал)',
      'nodes': nodes, 'connections': conns, 'active': False,
      'settings': {'executionOrder': 'v1', 'timezone': 'Europe/Moscow'},
      'pinData': {}, 'meta': {'templateCredsSetupCompleted': True}}
OUT.write_text(json.dumps(wf, ensure_ascii=False, indent=2))
names = [n['name'] for n in nodes]
assert len(names) == len(set(names)), 'дубли имён'
for a, c in conns.items():
    assert a in names, a
    for outs in c['main']:
        for t in outs: assert t['node'] in names, t['node']
print(len(nodes), 'nodes ok')
