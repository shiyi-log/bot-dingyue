import type { TelegramReadingPointEntry } from '#/api/telegram-reading';

import { createApp, h, nextTick, shallowRef } from 'vue';

import { afterEach, expect, it, vi } from 'vitest';

import { click } from '../commerce/commerce-test-helpers';
import { pendingResponse } from '../lightsail/pending-response';
import PointsLedger from './points-ledger.vue';

const request = vi.hoisted(() => vi.fn());
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));

const entry: TelegramReadingPointEntry = {
  balance_after: 103,
  bot: 1,
  checkin_date: '2026-12-26',
  created_at: '2026-12-26T19:59:59Z',
  delta: 5,
  expires_at: null,
  id: 1,
  kind: 'checkin',
  telegram_user_id: '9007199254740993',
  user: 5,
};

function page(results: TelegramReadingPointEntry[], count = results.length) {
  return { data: { count, next: null, previous: null, results } };
}

const body = () => document.body.textContent;
let unmount: () => void;

function mount() {
  const bot = shallowRef(1);
  const app = createApp(() => h(PointsLedger, { botId: bot.value }));
  const node = document.createElement('div');
  document.body.append(node);
  app.mount(node);
  unmount = () => app.unmount();
  return bot;
}

afterEach(() => {
  unmount();
  request.mockReset();
  document.body.replaceChildren();
});

it('流水按机器人分页，区分签到日和北京时间，完整显示大整数及兑换到期时间', async () => {
  const pending = pendingResponse();
  request.mockReturnValueOnce(pending.promise).mockResolvedValueOnce(
    page(
      [
        {
          ...entry,
          balance_after: 3,
          checkin_date: null,
          delta: -100,
          expires_at: '2027-01-05T20:00:00Z',
          id: 2,
          kind: 'redeem',
        },
      ],
      21,
    ),
  );
  mount();
  await vi.waitFor(() => expect(body()).toContain('正在加载积分流水'));
  expect(body()).not.toContain('暂无积分流水');
  pending.resolve(page([entry], 21));
  await vi.waitFor(() => expect(body()).toContain('9007199254740993'));
  const row = document.querySelector('tr[data-row-key="1"]')!;
  for (const label of [
    '签到',
    '+5',
    '103',
    '2026-12-26',
    '2026-12-27 03:59:59',
  ]) {
    expect(row.textContent).toContain(label);
  }
  document.querySelector<HTMLElement>('.ant-pagination-item-2')!.click();
  await vi.waitFor(() => expect(body()).toContain('兑换订阅'));
  expect(body()).toContain('-100');
  expect(body()).toContain('2027-01-06 04:00:00');
  expect(request.mock.calls[1]?.[0].url).toBe('/reading/points/');
  expect(request.mock.calls[1]?.[0].params).toEqual({
    bot: 1,
    page: 2,
    page_size: 20,
  });
});

it('快速切换机器人时不展示迟到的旧账号流水，刷新也要校验机器人归属', async () => {
  const old = pendingResponse();
  request
    .mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce(
      page([{ ...entry, bot: 2, telegram_user_id: 2_345_678 }]),
    )
    .mockResolvedValueOnce(page([entry]));
  const bot = mount();
  bot.value = 2;
  await vi.waitFor(() => expect(body()).toContain('2345678'));
  old.resolve(page([entry]));
  await nextTick();
  await nextTick();
  expect(body()).toContain('2345678');
  expect(body()).not.toContain('9007199254740993');
  await click('刷新流水');
  await vi.waitFor(() =>
    expect(body()).toContain('积分流水与所选机器人不一致'),
  );
  expect(body()).not.toContain('9007199254740993');
  expect(request.mock.calls[2]?.[0].params).toEqual({
    bot: 2,
    page: 1,
    page_size: 20,
  });
});

it('网络失败和空页分别显示，失败后允许重新加载', async () => {
  request
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(page([]));
  mount();
  await vi.waitFor(() => expect(body()).toContain('积分流水加载失败'));
  expect(body()).not.toContain('暂无积分流水');
  await click('重试');
  await vi.waitFor(() => expect(body()).toContain('暂无积分流水'));
  expect(request).toHaveBeenCalledTimes(2);
});
