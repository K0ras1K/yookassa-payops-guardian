import { useEffect, useState } from 'react';
import { api, LiveBotStatus } from './api';

/* Живые Telegram-боты демо (владельца и покупателя): один запрос статуса на экран, без опроса. */
export function useLiveBot(): LiveBotStatus | null {
  const [bot, setBot] = useState<LiveBotStatus | null>(null);
  useEffect(() => {
    let alive = true;
    api
      .telegramBotStatus()
      .then((s) => alive && s && setBot(s))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);
  return bot;
}
