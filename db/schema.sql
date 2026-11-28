-- Маркетинг в чате — фундамент базы данных.
-- Прототип использует salons и posts; остальные таблицы готовы для следующих шагов.

CREATE EXTENSION IF NOT EXISTS citext;

-- Салон (наш клиент)
CREATE TABLE salons (
    id            bigserial PRIMARY KEY,
    name          text        NOT NULL,
    city          text,
    site_url      text,
    style_prompt  text        NOT NULL DEFAULT '',   -- как писать в голосе салона
    tg_channel_id text,
    max_channel_id text,
    vk_group_id   text,
    owner_chat_ids text[]     NOT NULL DEFAULT '{}', -- кто одобряет посты
    is_active     boolean     NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- Покупатель салона. Ключ — телефон в формате E.164 (+79991234567).
CREATE TABLE customers (
    id          bigserial PRIMARY KEY,
    salon_id    bigint      NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
    phone       text        NOT NULL,
    name        text,
    messenger   text,                      -- max | tg | vk | phone | site
    messenger_user_id text,
    consent_pd_at        timestamptz,      -- согласие на обработку данных
    consent_ads_at       timestamptz,      -- отдельное согласие на рекламные напоминания
    unsubscribed_at      timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (salon_id, phone)
);

-- Повод покупателя: «ДР жены 14.03, напомнить»
CREATE TABLE occasions (
    id           bigserial PRIMARY KEY,
    customer_id  bigint      NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    kind         text        NOT NULL,     -- birthday | anniversary | mothers_day | other
    title        text,                     -- «ДР мамы»
    day          smallint    NOT NULL CHECK (day BETWEEN 1 AND 31),
    month        smallint    NOT NULL CHECK (month BETWEEN 1 AND 12),
    remind_days_before smallint[] NOT NULL DEFAULT '{7,2}',
    last_reminded_on date,
    is_active    boolean     NOT NULL DEFAULT true,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- Источник заявки: канал + метка/промокод/номер коллтрекинга
CREATE TABLE sources (
    id         bigserial PRIMARY KEY,
    salon_id   bigint NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
    channel    text   NOT NULL,           -- direct | vk | tg | max | site | maps | avito | reminder | other
    utm_campaign text,
    promo_code citext,
    tracking_phone text,
    note       text,
    UNIQUE (salon_id, promo_code)
);

-- Журнал всех входящих событий как есть (для отладки и повторной обработки)
CREATE TABLE events (
    id          bigserial PRIMARY KEY,
    salon_id    bigint REFERENCES salons(id) ON DELETE SET NULL,
    channel     text        NOT NULL,      -- tg | max | vk | site | phone | avito
    external_id text,                      -- id сообщения/обновления в канале
    payload     jsonb       NOT NULL,
    processed_at timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (channel, external_id)          -- защита от двойной обработки
);

-- Заявка (обращение покупателя)
CREATE TABLE leads (
    id           bigserial PRIMARY KEY,
    salon_id     bigint      NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
    customer_id  bigint      REFERENCES customers(id) ON DELETE SET NULL,
    source_id    bigint      REFERENCES sources(id) ON DELETE SET NULL,
    event_id     bigint      REFERENCES events(id) ON DELETE SET NULL,
    text         text,
    status       text        NOT NULL DEFAULT 'new'
                 CHECK (status IN ('new','answered','won','lost','spam')),
    first_reply_at timestamptz,
    alert_sent_at  timestamptz,           -- напоминание «нет ответа 10 минут»
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX leads_unanswered ON leads (created_at) WHERE status = 'new' AND alert_sent_at IS NULL;

-- Заказ (то, что идёт в «отчёт в заказах»)
CREATE TABLE orders (
    id           bigserial PRIMARY KEY,
    salon_id     bigint      NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
    lead_id      bigint      REFERENCES leads(id) ON DELETE SET NULL,
    customer_id  bigint      REFERENCES customers(id) ON DELETE SET NULL,
    amount_rub   numeric(12,2) NOT NULL CHECK (amount_rub >= 0),
    matched_by   text        CHECK (matched_by IN ('button','promo','phone','utm','crm','manual')),
    external_id  text,                     -- id в Posiflora и т.п.
    metrika_sent_at timestamptz,           -- выгружен в Метрику как офлайн-конверсия
    ordered_at   timestamptz NOT NULL DEFAULT now()
);

-- Пост: черновик → одобрен → опубликован
CREATE TABLE posts (
    id            bigserial PRIMARY KEY,
    salon_id      bigint      NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
    source_text   text,                    -- что прислал салон (подпись, расшифровка голосового)
    photo_file_id text,                    -- id фото в мессенджере
    variants      jsonb       NOT NULL DEFAULT '[]',
    chosen_index  smallint,
    final_text    text,
    status        text        NOT NULL DEFAULT 'new'
                  CHECK (status IN ('new','drafted','approved','published','failed','rejected')),
    review_chat_id text,                   -- кому отправили на одобрение
    publish_at    timestamptz,             -- null = сразу
    published     jsonb       NOT NULL DEFAULT '{}', -- {"tg": "msg_id", "vk": "...", "max": "..."}
    error         text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

-- Очередь отправки с повторами (публикации, напоминания, алерты)
CREATE TABLE outbox_jobs (
    id          bigserial PRIMARY KEY,
    kind        text        NOT NULL,      -- publish_post | remind_occasion | lead_alert | review_request | report
    payload     jsonb       NOT NULL,
    run_at      timestamptz NOT NULL DEFAULT now(),
    attempts    smallint    NOT NULL DEFAULT 0,
    max_attempts smallint   NOT NULL DEFAULT 5,
    status      text        NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','running','done','dead')),
    last_error  text,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX outbox_due ON outbox_jobs (run_at) WHERE status = 'pending';

-- Взять следующую задачу из очереди без гонок (для воркера)
-- SELECT * FROM outbox_jobs WHERE status='pending' AND run_at<=now()
--   ORDER BY run_at FOR UPDATE SKIP LOCKED LIMIT 1;

CREATE OR REPLACE FUNCTION touch_updated_at() RETURNS trigger AS $$
BEGIN NEW.updated_at = now(); RETURN NEW; END $$ LANGUAGE plpgsql;
CREATE TRIGGER posts_touch BEFORE UPDATE ON posts
    FOR EACH ROW EXECUTE FUNCTION touch_updated_at();
