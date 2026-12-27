import type { CommerceCdkCode } from '#/api/commerce-cdks';
import type { CommerceProduct } from '#/api/commerce-products';

import { createApp, nextTick, shallowRef } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { message } from 'ant-design-vue';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import Cdks from './cdks.vue';
import { button, choose, click, input } from './commerce-test-helpers';

const request = vi.hoisted(() => vi.fn());
const permissions = shallowRef<string[]>([]);
const disabled = shallowRef<string[]>([]);
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (code: string) => permissions.value.includes(code),
    moduleEnabled: (key: string) => !disabled.value.includes(key),
    session: { authenticated: true, user: { id: '5' } },
  }),
}));

const bots = [
  { id: 42, name: '测试商城', telegram_bot_id: '9007199254740993' },
  { id: 43, name: '其他商城', telegram_bot_id: '7002' },
] as const;
const path = '/commerce/cdks/';
const botPath = '/commerce/recharge-bots/';
const productPath = '/commerce/products/';
const batchId = '22222222-2222-4222-8222-222222222222';
const product: CommerceProduct = {
  bot: 42,
  bot_name: bots[0].name,
  cdk_enabled: true,
  currency: 'USDT',
  description: '',
  enabled: true,
  id: 7,
  name: '月度订阅',
  position: 1,
  price: '12.50',
  row: 1,
  service: null,
  sort_order: 0,
  stock: 4,
  subscription_days: 30,
  telegram_bot_id: bots[0].telegram_bot_id,
  version: 'product-v1',
};
const recharge: CommerceCdkCode = {
  amount: '20.500001',
  batch: 12,
  bot: 42,
  code_suffix: 'AAA111',
  created_at: '2026-12-20T01:00:00Z',
  currency: 'USDT',
  expires_at: null,
  id: '11111111-1111-4111-8111-111111111111',
  kind: 'recharge',
  product: null,
  product_name: null,
  redeemed_at: null,
  revoked_at: null,
  status: 'active',
  telegram_bot_id: bots[0].telegram_bot_id,
};
const redeemed: CommerceCdkCode = {
  ...recharge,
  amount: null,
  batch: 23,
  code_suffix: 'BBB222',
  currency: null,
  id: '33333333-3333-4333-8333-333333333333',
  kind: 'product',
  product: product.id,
  product_name: product.name,
  redeemed_at: '2026-12-20T02:00:00Z',
  status: 'redeemed',
};
const page = <T>(results: T[], count = results.length) => ({
  data: { count, next: null, previous: null, results },
});
const reads = () => request.mock.calls.filter(([c]) => c.url === path);
const writes = () => request.mock.calls.filter(([c]) => c.method);
const body = () => document.body.textContent;
const readOnly = ['commerce.orders.read', 'commerce.recharges'];
let unmount: (() => void) | undefined;

async function mount(query: Record<string, string> = {}) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { component: Cdks, name: 'CommerceCdks', path: '/admin/commerce/cdks' },
    ],
  });
  await router.push({ name: 'CommerceCdks', query });
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(Cdks).use(router);
  app.mount(host);
  unmount = () => app.unmount();
}

beforeEach(() => {
  permissions.value = [
    ...readOnly,
    'commerce.orders',
    'commerce.products.manage',
  ];
  disabled.value = [];
  let revoked = false;
  request.mockImplementation(({ url, params, method }) => {
    if (url === botPath) {
      return page(
        bots
          .filter((bot) => !params.id || params.id === bot.id)
          .slice(0, params.page_size),
      );
    }
    if (url === productPath) return page([product]);
    if (url === productPath + '7/') return { data: product };
    const owner = bots.find(
      (bot) => url === `/commerce/cdk-bots/${bot.id}/settings/`,
    );
    if (owner)
      return {
        data: {
          bot: owner.id,
          recharge_enabled: true,
          telegram_bot_id: owner.telegram_bot_id,
        },
      };
    const row: CommerceCdkCode = revoked
      ? { ...recharge, revoked_at: '2026-12-20T04:00:00Z', status: 'revoked' }
      : recharge;
    if (url === path) {
      if (params.bot === 43)
        return page([
          {
            ...row,
            bot: 43,
            telegram_bot_id: bots[1].telegram_bot_id,
            code_suffix: 'CCC333',
          },
        ]);
      return page(
        [row, redeemed].filter(
          (item) =>
            (!params.kind || item.kind === params.kind) &&
            (!params.status || item.status === params.status) &&
            (!params.product || item.product === params.product),
        ),
      );
    }
    if (url === path + recharge.id + '/revoke/' && method === 'POST') {
      revoked = true;
      return { data: { ...recharge, status: 'revoked' } };
    }
    if (
      url === path + 'generate-product/' ||
      url === path + 'generate-recharge/'
    ) {
      return {
        data: {
          batch: 24,
          codes: ['BOT-' + 'E'.repeat(48)],
          count: 1,
          expires_at: null,
          kind: url.endsWith('product/') ? 'product' : 'recharge',
        },
      };
    }
    throw new Error('不应触发其他请求');
  });
});

afterEach(() => {
  unmount?.();
  unmount = undefined;
  vi.restoreAllMocks();
  request.mockReset();
  sessionStorage.clear();
  document.body.replaceChildren();
});

it('默认机器人同时显示两种掩码，卡种、状态和批次组合查询且拒绝把明文放进请求', async () => {
  await mount();
  await vi.waitFor(() => expect(body()).toContain('AAA111'));
  expect(body()).toContain('BBB222');
  expect(body()).toContain('月度订阅');
  expect(body()).toContain('20.500001 USDT');
  expect(body()).toContain('已兑换');
  expect(reads()[0]?.[0].params).toMatchObject({
    bot: 42,
    page: 1,
    page_size: 50,
  });
  expect(reads()[0]?.[0].params.kind).toBeUndefined();
  await choose('卡密类型', '商品码');
  await vi.waitFor(() =>
    expect(reads().at(-1)?.[0].params.kind).toBe('product'),
  );
  await choose('卡密状态', '已兑换');
  await input('发码请求编号', batchId);
  await click('查询');
  expect(reads().at(-1)?.[0].params).toMatchObject({
    bot: 42,
    kind: 'product',
    page: 1,
    request_id: batchId,
    status: 'redeemed',
  });
  expect(body()).not.toContain('AAA111');
  await choose('卡密类型', '全部卡密');
  await vi.waitFor(() =>
    expect(reads().at(-1)?.[0].params.kind).toBeUndefined(),
  );
  expect(reads().at(-1)?.[0].params).toMatchObject({
    bot: 42,
    request_id: batchId,
    status: 'redeemed',
  });
  const before = reads().length;
  await input('发码请求编号', 'BOT-' + 'F'.repeat(48));
  await click('查询');
  expect(body()).toContain('不要输入兑换码');
  expect(reads()).toHaveLength(before);
  expect(writes()).toHaveLength(0);
});

it('只读用户只可查码，收回查看权限后清空列表', async () => {
  permissions.value = readOnly;
  await mount({ bot: '42' });
  await vi.waitFor(() => expect(body()).toContain('AAA111'));
  expect(button('作废')).toBeUndefined();
  expect(button('生成商品码')).toBeUndefined();
  expect(button('生成充值码')).toBeUndefined();
  expect(document.querySelector('[aria-label="开启充值码渠道"]')).toBeNull();
  expect(
    request.mock.calls.every(([c]) => c.url === path || c.url === botPath),
  ).toBe(true);
  permissions.value = [];
  await nextTick();
  expect(body()).not.toContain('AAA111');
  expect(writes()).toHaveLength(0);
});

it('翻页后切换卡种从第一页重新查询', async () => {
  const original = request.getMockImplementation()!;
  request.mockImplementation((config) =>
    config.url === path && !config.params.kind
      ? page(config.params.page === 2 ? [redeemed] : [recharge], 51)
      : original(config),
  );
  await mount();
  await vi.waitFor(() => expect(body()).toContain('AAA111'));
  document.querySelector<HTMLElement>('.ant-pagination-item-2')!.click();
  await vi.waitFor(() => expect(body()).toContain('BBB222'));
  expect(reads().at(-1)?.[0].params).toMatchObject({ bot: 42, page: 2 });
  await choose('卡密类型', '充值码');
  await vi.waitFor(() => expect(body()).toContain('AAA111'));
  expect(reads().at(-1)?.[0].params).toMatchObject({
    bot: 42,
    kind: 'recharge',
    page: 1,
  });
  expect(body()).not.toContain('BBB222');
});

it('商城关闭后不读取卡密也不能提交', async () => {
  disabled.value = ['commerce'];
  await mount({ bot: '42' });
  await nextTick();
  expect(request).not.toHaveBeenCalled();
  expect(button('生成充值码')).toBeUndefined();
});

it('商品和充值模块关闭后仍能查看和作废原卡密，不能发码', async () => {
  disabled.value = ['products', 'recharge'];
  await mount();
  await vi.waitFor(() => expect(body()).toContain('••••••AAA111'));
  expect(body()).toContain('••••••BBB222');
  expect(button('作废')?.disabled).toBe(false);
  expect(button('生成商品码')).toBeUndefined();
  expect(button('生成充值码')).toBeUndefined();
  expect(
    request.mock.calls.every(([c]) => c.url === path || c.url === botPath),
  ).toBe(true);
});

it('指定机器人不存在时不回退到其他机器人的卡密', async () => {
  await mount({ bot: '99' });
  await vi.waitFor(() => expect(body()).toContain('机器人不存在'));
  expect(request).toHaveBeenCalledTimes(1);
  expect(request.mock.calls[0]?.[0]).toMatchObject({
    params: { id: 99 },
    url: botPath,
  });
  expect(button('生成充值码')).toBeUndefined();
});

it('切换机器人后不能展示迟到的上一台机器人卡密', async () => {
  let release!: () => void;
  const stale = new Promise((resolve) => {
    release = () => resolve(page([recharge]));
  });
  const original = request.getMockImplementation()!;
  request.mockImplementation((config) =>
    config.url === path && config.params.bot === 42 ? stale : original(config),
  );
  await mount({ bot: '42' });
  await vi.waitFor(() => expect(reads()).toHaveLength(1));
  await choose('选择机器人', '其他商城 · #43');
  await vi.waitFor(() => expect(body()).toContain('CCC333'));
  release();
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(body()).not.toContain('AAA111');
  expect(body()).toContain('CCC333');
  expect(reads().at(-1)?.[0].params.bot).toBe(43);
});

it('作废仅可用于未兑换的码，确认后按当前机器人重新读取', async () => {
  await mount();
  await click('作废');
  expect(writes()).toHaveLength(0);
  await click('确认作废');
  await vi.waitFor(() => expect(body()).toContain('已作废'));
  expect(button('作废')).toBeUndefined();
  expect(writes()).toHaveLength(1);
  expect(writes()[0]?.[0]).toMatchObject({
    data: { bot: 42 },
    method: 'POST',
    url: path + recharge.id + '/revoke/',
  });
});

it.each(['充值码', '其他商品'])(
  '商品码作废等待期间切换到%s，按原码核验并刷新当前筛选',
  async (target) => {
    const success = vi.spyOn(message, 'success');
    const other = { ...product, id: 8, name: '季度订阅' };
    const active: CommerceCdkCode = {
      ...redeemed,
      redeemed_at: null,
      status: 'active',
    };
    let finish!: () => void;
    const revoke = new Promise<{ data: CommerceCdkCode }>((resolve) => {
      finish = () => resolve({ data: { ...active, status: 'revoked' } });
    });
    const original = request.getMockImplementation()!;
    request.mockImplementation((config) => {
      if (config.url === productPath) return page([product, other]);
      if (config.url === productPath + '8/') return { data: other };
      if (config.url === path && config.params.product === product.id)
        return page([active]);
      if (config.url === path + active.id + '/revoke/') return revoke;
      return original(config);
    });
    await mount();
    await vi.waitFor(() => expect(body()).toContain('AAA111'));
    await choose('选择商品', '月度订阅 · #7');
    await vi.waitFor(() => expect(body()).not.toContain('AAA111'));
    await click('作废');
    await click('确认作废');
    expect(writes()[0]?.[0].url).toBe(path + active.id + '/revoke/');

    await (target === '充值码'
      ? choose('卡密类型', '充值码')
      : choose('选择商品', '季度订阅 · #8'));
    const filter =
      target === '充值码'
        ? { kind: 'recharge' }
        : { kind: 'product', product: other.id };
    await vi.waitFor(() =>
      expect(reads().at(-1)?.[0].params).toMatchObject(filter),
    );
    const before = reads().length;
    finish();
    await vi.waitFor(() => expect(reads()).toHaveLength(before + 1));
    expect(body()).not.toContain('作废结果与所选兑换码不一致');
    expect(success).toHaveBeenCalledWith('兑换码已作废');
    expect(reads().at(-1)?.[0].params).toMatchObject(filter);
    expect(body()).not.toContain('BBB222');
    expect(writes()).toHaveLength(1);
  },
);

it('作废响应的机器人不符时仍然报告异常', async () => {
  const original = request.getMockImplementation()!;
  request.mockImplementation((config) =>
    config.url === path + recharge.id + '/revoke/'
      ? { data: { ...recharge, bot: 43, status: 'revoked' } }
      : original(config),
  );
  await mount();
  await click('作废');
  await click('确认作废');
  await vi.waitFor(() =>
    expect(body()).toContain('作废结果与所选兑换码不一致'),
  );
});

it('商品选择绑定列表和发码目标，生成后仅在一次性弹窗显示明文', async () => {
  await mount();
  await vi.waitFor(() => expect(body()).toContain('AAA111'));
  await choose('选择商品', '月度订阅 · #7');
  await click('生成商品码');
  expect(writes()).toHaveLength(0);
  expect(reads().at(-1)?.[0].params).toMatchObject({
    bot: 42,
    kind: 'product',
    product: 7,
  });
  await click('生成并显示一次');
  await vi.waitFor(() => expect(body()).toContain('只显示这一次'));
  expect(writes()[0]?.[0]).toMatchObject({
    data: {
      bot: 42,
      count: 1,
      product: 7,
      telegram_bot_id: bots[0].telegram_bot_id,
    },
    method: 'POST',
    url: path + 'generate-product/',
  });
  expect(
    document.querySelector<HTMLTextAreaElement>('[aria-label="一次性兑换码"]')
      ?.value,
  ).toBe('BOT-' + 'E'.repeat(48));
  await click('完成');
  await vi.waitFor(() =>
    expect(document.querySelector('[aria-label="一次性兑换码"]')).toBeNull(),
  );
  expect(writes()).toHaveLength(1);
  const issued = writes()[0]?.[0].data.request_id;
  expect(issued).toBeTruthy();
  expect(reads().at(-1)?.[0].params).toMatchObject({
    bot: 42,
    kind: 'product',
    product: 7,
    request_id: issued,
  });
});

it('商品详情中的机器人身份改变时阻止发码', async () => {
  const original = request.getMockImplementation()!;
  request.mockImplementation((config) =>
    config.url === productPath + '7/'
      ? { data: { ...product, telegram_bot_id: bots[1].telegram_bot_id } }
      : original(config),
  );
  await mount();
  await vi.waitFor(() => expect(body()).toContain('AAA111'));
  await choose('选择商品', '月度订阅 · #7');
  await vi.waitFor(() => expect(body()).toContain('机器人身份已变化'));
  expect(button('生成商品码')?.disabled).toBe(true);
  expect(writes()).toHaveLength(0);
});

it('充值码生成绑定选中机器人身份、币种和精确金额', async () => {
  await mount({ bot: '43' });
  await click('生成充值码');
  await input('单个充值金额', '3.000001');
  await click('生成并显示一次');
  await vi.waitFor(() => expect(body()).toContain('只显示这一次'));
  expect(writes()).toHaveLength(1);
  expect(writes()[0]?.[0]).toMatchObject({
    data: {
      bot: 43,
      count: 1,
      amount: '3.000001',
      currency: 'USDT',
      telegram_bot_id: bots[1].telegram_bot_id,
    },
    method: 'POST',
    url: path + 'generate-recharge/',
  });
  await click('完成');
  const issued = writes()[0]?.[0].data.request_id;
  expect(issued).toBeTruthy();
  await vi.waitFor(() =>
    expect(reads().at(-1)?.[0].params).toMatchObject({
      bot: 43,
      kind: 'recharge',
      request_id: issued,
    }),
  );
});
