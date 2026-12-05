import React, { useEffect, useState } from 'react';
import { api, Tenant } from './api';
import { useLiveBot } from './useLiveBot';
import { Icon, IconName } from './Icon';

/* Подключение магазина за 60 секунд: 1. Магазин и ЮKassa → 2. Почта и Telegram → 3. Правила и запуск.
   И отдельный лист «Свой Telegram-бот» для уже подключённого магазина. */

type Preset = Tenant['preset'];
type Mode = Tenant['mode'];
type TgMode = 'builtin' | 'own';

export const INBOUND_URL = 'https://payops.harnessly.ru/api/channels/inbound';

const PRESETS: Array<{ id: Preset; name: string; law: string; scale: string; icon: IconName }> = [
  { id: 'events_fz193', name: 'Билеты и мероприятия', law: 'ФЗ-193', scale: '100% за 10+ дней · 50% за 5–9 · 30% за 3–4', icon: 'file-text' },
  { id: 'ecommerce_14d', name: 'Интернет-магазин', law: '14 дней', scale: '100% в течение 14 дней, позже — решаете вы', icon: 'credit-card' },
  { id: 'saas_dunning', name: 'Подписки и SaaS', law: 'Dunning', scale: 'Пропорционально и автодобор упавших продлений', icon: 'rotate-cw' },
];

const TAX: Array<{ code: number; name: string }> = [
  { code: 1, name: 'ОСН' },
  { code: 2, name: 'УСН доходы' },
  { code: 3, name: 'УСН доходы − расходы' },
  { code: 6, name: 'Патент' },
];

const STEPS = ['Магазин и ЮKassa', 'Почта и Telegram', 'Правила и запуск'];

const slug = (s: string) =>
  s
    .toLowerCase()
    .replace(/[·(].*$/, '')
    .trim()
    .replace(/[а-яё]/g, (c) => {
      const m: Record<string, string> = { а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z', и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r', с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'c', ч: 'ch', ш: 'sh', щ: 'sch', ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya' };
      return m[c] ?? '';
    })
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '') || 'shop';

/* Тест своего бота: простой GET в Bot API прямо из браузера — токен уходит только в Telegram. */
async function pingTelegram(token: string, chatId: string, shop: string) {
  const text = `✅ Операционист ЮKassa на связи: «${shop}». Сюда будут приходить карточки с одной кнопкой.`;
  const url = `https://api.telegram.org/bot${encodeURIComponent(token)}/sendMessage?chat_id=${encodeURIComponent(chatId)}&text=${encodeURIComponent(text)}`;
  const res = await fetch(url);
  const data = await res.json().catch(() => ({}));
  if (!data.ok) throw new Error(data.description || `Telegram ответил ${res.status}`);
}

/* ───────────── поля канала: общие для мастера и листа ───────────── */

interface ChannelState {
  support: string;
  tgMode: TgMode;
  chatId: string;
  botToken: string;
  brief: string;
}

const Copy: React.FC<{ text: string }> = ({ text }) => {
  const [done, setDone] = useState(false);
  return (
    <button
      className="ob-copy"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
          window.setTimeout(() => setDone(false), 1600);
        } catch {
          /* выделят руками */
        }
      }}
    >
      <Icon name={done ? 'check' : 'copy'} size={14} /> {done ? 'Скопировано' : 'Копировать'}
    </button>
  );
};

const ChannelFields: React.FC<{
  v: ChannelState;
  set: (p: Partial<ChannelState>) => void;
  shopName: string;
  serverTest?: () => Promise<string>;
}> = ({ v, set, shopName, serverTest }) => {
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const liveBot = useLiveBot();

  const runTest = async () => {
    setTesting(true);
    setTest(null);
    try {
      if (serverTest) setTest({ ok: true, text: await serverTest() });
      else {
        await pingTelegram(v.botToken.trim(), v.chatId.trim(), shopName);
        setTest({ ok: true, text: 'Тест пришёл в ваш Telegram' });
      }
    } catch (e: any) {
      setTest({ ok: false, text: e.message || 'Telegram не ответил' });
    } finally {
      setTesting(false);
    }
  };

  return (
    <div className="ob-fields">
      <label className="field">
        <span>Почта поддержки</span>
        <input className="input" type="email" value={v.support} onChange={(e) => set({ support: e.target.value })} />
        <small>Адрес, на который пишут покупатели.</small>
      </label>
      {liveBot?.client_bot_enabled && liveBot.client_bot_url && (
          <a className="tg-live" href={liveBot.client_bot_url} target="_blank" rel="noopener noreferrer">
            <span className="tg-live-ic">
              <Icon name="message-square" size={16} />
            </span>
            <span className="tg-live-t">
              <b>
                Написать как покупатель: {liveBot.client_bot_username} <Icon name="arrow-up-right" size={14} />
              </b>
              <small>Живой бот покупателя: напишите про возврат и посмотрите, что придёт владельцу</small>
            </span>
          </a>
        )}

      <div className="field">
        <span>Куда пересылать входящие</span>
        <div className="ob-url">
          <code className="mono">{INBOUND_URL}</code>
          <Copy text={INBOUND_URL} />
        </div>
        <small>Правило пересылки в Яндекс 360, Gmail или Postmark — письма сразу попадают агенту.</small>
      </div>

      <div className="field">
        <span>Telegram владельца</span>
        <div className="ob-options two">
          <button className="ob-option" aria-pressed={v.tgMode === 'builtin'} onClick={() => set({ tgMode: 'builtin' })}>
            <span className="ic sm">
              <Icon name="sparkles" size={16} />
            </span>
            <span>
              <b>Встроенный для демо</b>
              <small>Чат бота прямо на экране «В работе»</small>
            </span>
          </button>
          <button className="ob-option" aria-pressed={v.tgMode === 'own'} onClick={() => set({ tgMode: 'own' })}>
            <span className="ic sm">
              <Icon name="send" size={16} />
            </span>
            <span>
              <b>Мой Telegram</b>
              <small>Кнопки придут в ваш чат с ботом</small>
            </span>
          </button>
        </div>
        {liveBot?.enabled && liveBot.bot_url && (
          <a className="tg-live" href={liveBot.bot_url} target="_blank" rel="noopener noreferrer">
            <span className="tg-live-ic">
              <Icon name="send" size={16} />
            </span>
            <span className="tg-live-t">
              <b>
                Открыть {liveBot.bot_username} <Icon name="arrow-up-right" size={14} />
              </b>
              <small>Живой бот демо: нажмите /start, и карточки с кнопками придут на телефон</small>
            </span>
          </a>
        )}
      </div>

      {v.tgMode === 'own' && (
        <div className="ob-sub">
          <div className="row2">
            <label className="field">
              <span>chat_id</span>
              <input className="input mono" inputMode="numeric" placeholder="123456789" value={v.chatId} onChange={(e) => set({ chatId: e.target.value })} />
            </label>
            <label className="field">
              <span>Токен бота · по желанию</span>
              <input
                className="input"
                type="password"
                autoComplete="off"
                placeholder="От @BotFather"
                value={v.botToken}
                onChange={(e) => set({ botToken: e.target.value })}
              />
            </label>
          </div>
          <div className="ob-test">
            <button
              className="btn btn-secondary btn-sm"
              disabled={testing || !v.chatId.trim() || (!serverTest && !v.botToken.trim())}
              onClick={runTest}
            >
              {testing ? <span className="spin" /> : <Icon name="send" size={15} />} Отправить тест в Telegram
            </button>
            {test && (
              <span className={`pill ${test.ok ? 'ok' : 'bad'}`}>
                <Icon name={test.ok ? 'check' : 'x'} size={13} /> {test.text}
              </span>
            )}
          </div>
          <small className="ob-note">
            <Icon name="lock" size={12} /> chat_id подскажет @userinfobot. Токен шифруется AES-256-GCM и больше нигде не показывается.
          </small>
        </div>
      )}

      <label className="field ob-time">
        <span>Утренний обход</span>
        <input className="input mono" type="time" value={v.brief} onChange={(e) => set({ brief: e.target.value })} />
        <small>Каждое утро — сводка в Telegram: деньги, упавшие продления, чеки.</small>
      </label>
    </div>
  );
};

/* ───────────── мастер ───────────── */

export const Onboarding: React.FC<{
  onClose: () => void;
  onDone: (t: Tenant) => void;
}> = ({ onClose, onDone }) => {
  const [step, setStep] = useState(0);
  const [sec, setSec] = useState(0);
  const [name, setName] = useState('Кофемания · Онлайн-заказы');
  const [shop, setShop] = useState('3015540');
  const [mode, setMode] = useState<Mode>('sandbox');
  const [token, setToken] = useState('');
  const [probe, setProbe] = useState<{ ok: boolean; count: number; tools: string[]; error?: string } | null>(null);
  const [probing, setProbing] = useState(false);
  const [ch, setCh] = useState<ChannelState>({ support: 'support@coffeemania.ru', tgMode: 'builtin', chatId: '', botToken: '', brief: '09:00' });
  const [supportTouched, setSupportTouched] = useState(false);
  const [preset, setPreset] = useState<Preset>('ecommerce_14d');
  const [limit, setLimit] = useState(1500);
  const [tax, setTax] = useState(2);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  useEffect(() => {
    const t = window.setInterval(() => setSec((s) => s + 1), 1000);
    return () => window.clearInterval(t);
  }, []);

  useEffect(() => {
    if (!supportTouched) setCh((c) => ({ ...c, support: `support@${slug(name)}.ru` }));
  }, [name, supportTouched]);

  useEffect(() => {
    setProbe(null);
  }, [token, mode]);

  const runProbe = async () => {
    setProbing(true);
    setProbe(null);
    try {
      setProbe(await api.probeMcp({ mcp_token: token.trim() }));
    } catch (e: any) {
      setProbe({ ok: false, count: 0, tools: [], error: e.message });
    } finally {
      setProbing(false);
    }
  };

  const step1Ok = !!name.trim() && !!shop.trim() && (mode === 'sandbox' || !!probe?.ok);
  const step2Ok = /.+@.+\..+/.test(ch.support.trim()) && (ch.tgMode === 'builtin' || !!ch.chatId.trim());

  const next = () => {
    setErr('');
    if (step === 0 && !step1Ok) return setErr(mode === 'live_mcp' && !probe?.ok ? 'Сначала проверьте ключ' : 'Нужны название и ShopID');
    if (step === 1 && !step2Ok) return setErr(ch.tgMode === 'own' ? 'Укажите chat_id или выберите встроенный Telegram' : 'Проверьте почту поддержки');
    setStep((s) => Math.min(2, s + 1));
  };

  const launch = async () => {
    setBusy(true);
    setErr('');
    try {
      const t = await api.createTenant({
        name: name.trim(),
        shop_id: shop.trim(),
        mode,
        preset,
        mcp_token: mode === 'live_mcp' ? token.trim() : '',
        policy: { auto_refund_limit_rub: limit, tax_system_code: tax },
      });
      const own = ch.tgMode === 'own';
      const res = await api.configureChannels({
        tenant_id: t.id,
        support_email: ch.support.trim(),
        morning_brief_time: ch.brief || '09:00',
        chat_id: own ? ch.chatId.trim() : '',
        bot_token: own ? ch.botToken.trim() : '',
        send_test: own && !!ch.botToken.trim(),
      });
      setToken('');
      onDone((res.tenant as Tenant) || t);
    } catch (e: any) {
      setErr(e.message || 'Не получилось подключить');
    } finally {
      setBusy(false);
    }
  };

  const mmss = `${String(Math.floor(sec / 60)).padStart(2, '0')}:${String(sec % 60).padStart(2, '0')}`;
  const p = PRESETS.find((x) => x.id === preset)!;

  return (
    <div className="scrim ob-scrim" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="ob" role="dialog" aria-modal="true" aria-label="Подключить магазин">
        <header className="ob-head">
          <div>
            <h2>Подключить магазин за 60 секунд</h2>
            <span className={`ob-timer ${sec > 60 ? 'late' : ''}`}>
              <Icon name="clock" size={13} /> {mmss}
            </span>
          </div>
          <button className="icon-btn" onClick={onClose} aria-label="Закрыть">
            <Icon name="x" size={20} />
          </button>
        </header>

        <ol className="ob-steps">
          {STEPS.map((s, i) => (
            <li key={s} className={i < step ? 'done' : i === step ? 'on' : ''}>
              <button disabled={i > step} onClick={() => i < step && setStep(i)}>
                <span className="ob-num">{i < step ? <Icon name="check" size={13} /> : i + 1}</span>
                <span className="ob-label">{s}</span>
              </button>
            </li>
          ))}
        </ol>

        <div className="ob-body" key={step}>
          {step === 0 && (
            <div className="ob-fields">
              <div className="row2">
                <label className="field">
                  <span>Название магазина</span>
                  <input className="input" value={name} onChange={(e) => setName(e.target.value)} autoFocus />
                </label>
                <label className="field">
                  <span>ShopID в ЮKassa</span>
                  <input className="input mono" inputMode="numeric" value={shop} onChange={(e) => setShop(e.target.value)} />
                </label>
              </div>

              <div className="field">
                <span>Как подключаем ЮKassa</span>
                <div className="ob-options two">
                  <button className="ob-option" aria-pressed={mode === 'live_mcp'} onClick={() => setMode('live_mcp')}>
                    <span className="ic sm t-ok">
                      <Icon name="key" size={16} />
                    </span>
                    <span>
                      <b>Реальный ключ ЮKassa</b>
                      <small>Агент работает с настоящими платежами магазина</small>
                    </span>
                  </button>
                  <button className="ob-option" aria-pressed={mode === 'sandbox'} onClick={() => setMode('sandbox')}>
                    <span className="ic sm t-warn">
                      <Icon name="sparkles" size={16} />
                    </span>
                    <span>
                      <b>Демо-стенд без ключа</b>
                      <small>Песочница с примерами платежей и писем</small>
                    </span>
                  </button>
                </div>
              </div>

              {mode === 'live_mcp' && (
                <div className="ob-sub">
                  <label className="field">
                    <span>Ключ ЮKassa</span>
                    <div className="ob-inline">
                      <input
                        className="input"
                        type="password"
                        autoComplete="off"
                        placeholder="Личный кабинет ЮKassa → Интеграция"
                        value={token}
                        onChange={(e) => setToken(e.target.value)}
                      />
                      <button className="btn btn-secondary" disabled={!token.trim() || probing} onClick={runProbe}>
                        {probing ? <span className="spin" /> : <Icon name="shield-check" size={16} />} Проверить ключ
                      </button>
                    </div>
                  </label>
                  {probe?.ok && (
                    <div className="ob-probe ok">
                      <span className="ic sm t-ok">
                        <Icon name="check" size={16} />
                      </span>
                      <div>
                        <b>
                          Подключено: {probe.count} из {Math.max(9, probe.count)} операций ЮKassa · ключ зашифрован
                        </b>
                        <div className="ob-tools">
                          {probe.tools.slice(0, 9).map((t) => (
                            <span key={t} className="mono">
                              {t}
                            </span>
                          ))}
                        </div>
                      </div>
                    </div>
                  )}
                  {probe && !probe.ok && (
                    <div className="ob-probe bad">
                      <span className="ic sm t-bad">
                        <Icon name="x" size={16} />
                      </span>
                      <div>
                        <b>Ключ не подошёл</b>
                        <small>{probe.error || 'ЮKassa не ответила'}</small>
                      </div>
                    </div>
                  )}
                  <small className="ob-note">
                    <Icon name="lock" size={12} /> Ключ сразу шифруется AES-256-GCM. Агент не может потратить больше, чем разрешат правила.
                  </small>
                </div>
              )}
            </div>
          )}

          {step === 1 && (
            <ChannelFields
              v={ch}
              shopName={name}
              set={(patch) => {
                if (patch.support !== undefined) setSupportTouched(true);
                setCh((c) => ({ ...c, ...patch }));
              }}
            />
          )}

          {step === 2 && (
            <div className="ob-fields">
              <div className="field">
                <span>Правило возврата</span>
                <div className="ob-options three">
                  {PRESETS.map((x) => (
                    <button key={x.id} className="ob-option col" aria-pressed={preset === x.id} onClick={() => setPreset(x.id)}>
                      <span className="ob-law">{x.law}</span>
                      <b>{x.name}</b>
                      <small>{x.scale}</small>
                    </button>
                  ))}
                </div>
              </div>

              <div className="row2">
                <label className="field">
                  <span>Сам возвращает до</span>
                  <div className="ob-money">
                    <input className="input" type="number" min={0} step={100} value={limit} onChange={(e) => setLimit(Number(e.target.value))} />
                    <span>₽</span>
                  </div>
                  <div className="chips">
                    {[1000, 1500, 3000].map((v) => (
                      <button key={v} className="chip" aria-pressed={limit === v} onClick={() => setLimit(v)}>
                        {v.toLocaleString('ru-RU')} ₽
                      </button>
                    ))}
                  </div>
                </label>
                <label className="field">
                  <span>Система налогообложения</span>
                  <select className="input select" value={tax} onChange={(e) => setTax(Number(e.target.value))}>
                    {TAX.map((t) => (
                      <option key={t.code} value={t.code}>
                        {t.name}
                      </option>
                    ))}
                  </select>
                  <small>Для чеков 54-ФЗ, которые агент пробивает сам.</small>
                </label>
              </div>

              <div className="ob-summary">
                <div>
                  <Icon name="inbox" size={16} />
                  <span>
                    Письма на <b className="mono">{ch.support}</b>
                  </span>
                </div>
                <div>
                  <Icon name="shield-check" size={16} />
                  <span>
                    {p.name}: до <b>{limit.toLocaleString('ru-RU')} ₽</b> агент возвращает сам, больше — кнопкой
                  </span>
                </div>
                <div>
                  <Icon name="send" size={16} />
                  <span>
                    {ch.tgMode === 'own' ? 'Кнопки — в ваш Telegram' : 'Кнопки — во встроенный Telegram'}, обход в <b>{ch.brief}</b>
                  </span>
                </div>
              </div>
            </div>
          )}
        </div>

        <footer className="ob-foot">
          {err && (
            <span className="ob-err">
              <Icon name="triangle-alert" size={14} /> {err}
            </span>
          )}
          <span className="grow" />
          {step > 0 && (
            <button className="btn btn-ghost" disabled={busy} onClick={() => setStep((s) => s - 1)}>
              Назад
            </button>
          )}
          {step < 2 ? (
            <button className="btn btn-primary" onClick={next}>
              Далее <Icon name="arrow-right" size={16} />
            </button>
          ) : (
            <button className="btn btn-primary btn-lg" disabled={busy} onClick={launch}>
              {busy ? <span className="spin" /> : <Icon name="zap" size={18} />} Запустить Операциониста
            </button>
          )}
        </footer>
      </div>
    </div>
  );
};

/* ───────────── свой бот для уже подключённого магазина ───────────── */

export const BotSheet: React.FC<{
  tenant: Tenant;
  onClose: () => void;
  onSaved: (t: Tenant, note: string) => void;
}> = ({ tenant, onClose, onSaved }) => {
  const [ch, setCh] = useState<ChannelState>({
    support: tenant.policy.support_email || '',
    tgMode: tenant.policy.telegram_chat_id ? 'own' : 'builtin',
    chatId: tenant.policy.telegram_chat_id || '',
    botToken: '',
    brief: tenant.policy.morning_brief_time || '09:00',
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  const save = async (sendTest: boolean) => {
    const own = ch.tgMode === 'own';
    const res = await api.configureChannels({
      tenant_id: tenant.id,
      support_email: ch.support.trim(),
      morning_brief_time: ch.brief || '09:00',
      chat_id: own ? ch.chatId.trim() : '',
      ...(own && ch.botToken.trim() ? { bot_token: ch.botToken.trim() } : {}),
      send_test: sendTest,
    });
    return res;
  };

  return (
    <div className="scrim ob-scrim" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="ob" role="dialog" aria-modal="true" aria-label="Почта и Telegram">
        <header className="ob-head">
          <div>
            <h2>Почта и Telegram</h2>
            <span className="ob-sub-title">{tenant.name}</span>
          </div>
          <button className="icon-btn" onClick={onClose} aria-label="Закрыть">
            <Icon name="x" size={20} />
          </button>
        </header>
        <div className="ob-body">
          <ChannelFields
            v={ch}
            shopName={tenant.name}
            set={(patch) => setCh((c) => ({ ...c, ...patch }))}
            serverTest={async () => {
              const res = await save(true);
              const r = res.test_result || {};
              if (!r.sent) throw new Error(r.reason === 'missing_bot_token_or_chat_id' ? 'Нужны и chat_id, и токен бота' : r.error || r.reason || 'Telegram не принял сообщение');
              return 'Тест пришёл в ваш Telegram';
            }}
          />
        </div>
        <footer className="ob-foot">
          {err && (
            <span className="ob-err">
              <Icon name="triangle-alert" size={14} /> {err}
            </span>
          )}
          <span className="grow" />
          <button className="btn btn-ghost" onClick={onClose}>
            Отмена
          </button>
          <button
            className="btn btn-primary"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              setErr('');
              try {
                const res = await save(false);
                onSaved(res.tenant as Tenant, ch.tgMode === 'own' ? 'Кнопки будут приходить и в ваш Telegram' : 'Сохранено');
              } catch (e: any) {
                setErr(e.message || 'Не сохранилось');
              } finally {
                setBusy(false);
              }
            }}
          >
            {busy ? <span className="spin" /> : null} Сохранить
          </button>
        </footer>
      </div>
    </div>
  );
};
