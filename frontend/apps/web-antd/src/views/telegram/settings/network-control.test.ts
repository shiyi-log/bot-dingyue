import type { VNode } from 'vue';

import type { NetworkControls, NetworkRow } from '#/api/network-control';

import { createApp, h, KeepAlive, nextTick, reactive } from 'vue';
import { createMemoryHistory, createRouter, RouterView } from 'vue-router';

import { afterEach, expect, it, vi } from 'vitest';

import Settings from './index.vue';

const { connections, general, request } = vi.hoisted(() => ({
  connections: vi.fn(),
  general: vi.fn(),
  request: vi.fn(),
}));
const auth = reactive({
  can: vi.fn((_key: string) => true),
  session: {
    authenticated: true,
    local_access: false,
    user: { id: 'operator' },
  },
  settingsAllowed: true,
});
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/api/bot-settings', () => ({ getBotSettingsApi: general }));
vi.mock('#/store', () => ({ useAuthStore: () => auth }));
vi.mock('./runtime-connections.vue', () => ({
  default: { mounted: connections, render: () => h('div') },
}));
vi.mock('./NetworkOptions.vue', () => ({
  default: {
    emits: ['saved'],
    setup:
      (_props: unknown, { emit }: { emit: (event: string) => void }) =>
      () =>
        h('button', { onClick: () => emit('saved') }, '保存节点与通知参数'),
  },
}));

const path = '/network-controls/';
const telegram: NetworkRow = {
  detail: '轮询与消息发送已关闭',
  enabled: false,
  key: 'telegram',
  label: 'Telegram Bot API',
  last_error_at: null,
  last_success_at: null,
  source: 'environment',
  state: 'off',
  version: 0,
  workers: ['run_bot', 'process_private_messages'],
};
const tron: NetworkRow = {
  ...telegram,
  detail: '节点暂时不可用',
  key: 'tron',
  label: 'TRON 只读网络',
  enabled: true,
  source: 'database',
  version: 4,
  state: 'partial',
  workers: [],
};
function snapshot(changes: Partial<NetworkControls> = {}) {
  const data: NetworkControls = {
    active_recharges: 2,
    broadcast_ready: false,
    can_manage: true,
    networks: [telegram, tron],
    pending_messages: 7,
    recharge_ready: false,
    workers: [
      {
        key: 'process_private_messages',
        label: '私聊任务',
        detail: '请核对投递进程',
        state: 'stale',
        heartbeat_at: '2026-12-19T01:05:00Z',
      },
    ],
    ...changes,
  };
  return { data };
}

function readySnapshot() {
  return snapshot({
    broadcast_ready: true,
    recharge_ready: true,
    networks: [
      {
        ...telegram,
        enabled: true,
        state: 'running',
        detail: '轮询与投递正常',
      },
      { ...tron, state: 'running', detail: '扫块正常' },
    ],
    workers: [
      'run_bot',
      'process_private_messages',
      'scan_tron_blocks',
      'recharge',
    ].map((key) => ({
      key,
      label: key,
      detail: '任务正常',
      state: 'running',
      heartbeat_at: '2026-12-19T01:05:00Z',
    })),
  });
}

const writes = () =>
  request.mock.calls.filter(([config]) => config.method === 'PATCH');
const text = () => document.body.textContent?.replaceAll(/\s+/gu, '');
function button(label: string) {
  const el = [...document.querySelectorAll('button')].find(
    (node) => node.textContent?.replaceAll(/\s+/gu, '') === label,
  );
  if (!el) throw new Error(`找不到按钮 ${label}`);
  return el;
}

let unmount: (() => void) | undefined;
async function mount() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        component: Settings,
        name: 'TelegramBotSettings',
        path: '/admin/settings',
      },
      { component: { render: () => '其他页面' }, path: '/other' },
      { component: { render: () => '管理员登录' }, path: '/auth/login' },
    ],
  });
  await router.push('/admin/settings?tab=network&context=keep');
  const app = createApp(() =>
    h(RouterView, null, {
      default: ({ Component }: { Component: VNode }) =>
        h(KeepAlive, null, () => Component),
    }),
  ).use(router);
  const host = document.createElement('div');
  document.body.append(host);
  app.mount(host);
  unmount = () => app.unmount();
  await vi.waitFor(() => expect(request).toHaveBeenCalled());
  await nextTick();
  return router;
}
afterEach(() => {
  unmount?.();
  unmount = undefined;
  auth.session.authenticated = true;
  auth.session.local_access = false;
  auth.session.user.id = 'operator';
  auth.settingsAllowed = true;
  auth.can.mockReset();
  vi.restoreAllMocks();
  vi.useRealTimers();
  request.mockReset();
  general.mockReset();
  connections.mockReset();
  document.body.replaceChildren();
});

it('保留后台任务状态和参数，彻底移除网络调用卡片、开关、提交弹窗和写入', async () => {
  request.mockResolvedValue(readySnapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('保存节点与通知参数'));
  expect(text()).toContain('后台任务状态');
  expect(text()).toContain('任务正常');
  expect(request).toHaveBeenCalledTimes(1);
  expect(request.mock.calls[0]?.[0].url).toBe(path);
  for (const phrase of [
    '网络调用',
    '待发7条',
    '待到账2笔',
    '单发与群发共用的投递任务',
    '确认开启',
    '确认关闭',
    'TelegramBotAPI',
    'TRON只读网络',
  ]) {
    expect(text()).not.toContain(phrase);
  }
  expect(document.querySelector('[role="switch"]')).toBeNull();
  expect(document.querySelector('[role="dialog"]')).toBeNull();
  button('保存节点与通知参数').click();
  await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(writes()).toHaveLength(0);
});

it('任务直达独立加载，展示心跳和只读权限，切回基础设置保留其他查询参数', async () => {
  request.mockResolvedValue(snapshot({ can_manage: false }));
  general.mockRejectedValue(new Error('读取基础设置失败'));
  const router = await mount();
  await vi.waitFor(() => expect(text()).toContain('只读模式'));
  expect(request.mock.calls[0]?.[0].url).toBe(path);
  expect(general).not.toHaveBeenCalled();
  expect(text()).toContain('心跳已过期');
  expect(text()).toContain('请核对投递进程');
  expect(text()).toContain('09:05:00');
  expect(text()).not.toContain('保存节点与通知参数');
  const generalTab = [...document.querySelectorAll('label')]
    .find((row) => row.textContent?.trim() === '基础设置')
    ?.querySelector('input');
  expect(generalTab).toBeTruthy();
  generalTab?.click();
  await vi.waitFor(() => expect(general).toHaveBeenCalledTimes(1));
  expect(router.currentRoute.value.query).toEqual({ context: 'keep' });
  expect(writes()).toHaveLength(0);
});

it('缓存的运行设置忽略其他路由的标签，首次进入基础设置才加载并保留草稿', async () => {
  request.mockResolvedValue(snapshot());
  general.mockResolvedValue({
    telegram_api_id: '123',
    tron_api_key_previews: [],
    tron_api_url: 'https://example.com',
  });
  const router = await mount();
  await router.push('/other');
  await nextTick();
  expect(text()).toBe('其他页面');
  expect(general).not.toHaveBeenCalled();
  expect(connections).not.toHaveBeenCalled();

  await router.push('/admin/settings?tab=network');
  await vi.waitFor(() => expect(text()).toContain('私聊任务'));
  expect(general).not.toHaveBeenCalled();
  expect(connections).not.toHaveBeenCalled();

  await router.push('/admin/settings');
  const apiId = () =>
    document.querySelector<HTMLInputElement>(
      'input[placeholder*="TELEGRAM_API_ID"]',
    );
  await vi.waitFor(() => expect(apiId()?.value).toBe('123'));
  const draft = apiId();
  if (!draft) throw new Error('找不到 Telegram API ID');
  draft.value = '456';
  draft.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();

  request.mockClear();
  await router.push('/other?tab=network');
  await nextTick();
  expect(request).not.toHaveBeenCalled();
  await router.push('/admin/settings');
  await nextTick();
  expect(apiId()?.value).toBe('456');
  expect(general).toHaveBeenCalledTimes(1);
  expect(connections).toHaveBeenCalledTimes(1);
});

it('本机只读身份提供员工管理员登录入口', async () => {
  auth.session.authenticated = false;
  auth.session.local_access = true;
  request.mockResolvedValue(snapshot({ can_manage: false }));
  await mount();
  await vi.waitFor(() => expect(text()).toContain('只读模式'));
  const login = [...document.querySelectorAll('a')].find((link) =>
    link.textContent?.includes('登录员工超级管理员账号'),
  );
  expect(login?.getAttribute('href')).toContain('/login');
  expect(login?.getAttribute('href')).toContain('/admin/settings?tab=network');
});

it('任务列表为空及响应损坏时可手动刷新恢复', async () => {
  request
    .mockResolvedValueOnce(snapshot({ networks: [], workers: [] }))
    .mockResolvedValueOnce(snapshot({ pending_messages: -1 }))
    .mockResolvedValueOnce(snapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('暂无任务心跳'));
  button('刷新状态').click();
  await vi.waitFor(() => expect(text()).toContain('无法读取运行状态'));
  button('刷新状态').click();
  await vi.waitFor(() => expect(text()).toContain('心跳已过期'));
  expect(writes()).toHaveLength(0);
});

it('每五秒刷新任务，页面隐藏或卸载时停止轮询，恢复时重读', async () => {
  vi.useFakeTimers();
  const visibility = vi
    .spyOn(document, 'visibilityState', 'get')
    .mockReturnValue('visible');
  request.mockResolvedValueOnce(readySnapshot()).mockResolvedValue(snapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('任务正常'));
  await vi.advanceTimersByTimeAsync(4000);
  expect(request).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1000);
  expect(text()).toContain('心跳已过期');
  expect(writes()).toHaveLength(0);
  visibility.mockReturnValue('hidden');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(30_000);
  expect(request).toHaveBeenCalledTimes(2);
  expect(text()).not.toContain('心跳已过期');
  visibility.mockReturnValue('visible');
  document.dispatchEvent(new Event('visibilitychange'));
  await nextTick();
  expect(request).toHaveBeenCalledTimes(3);
  unmount?.();
  unmount = undefined;
  await vi.advanceTimersByTimeAsync(20_000);
  expect(request).toHaveBeenCalledTimes(3);
});

it('撤销运行设置权限立即清除状态并停止轮询，恢复权限只重读一次', async () => {
  vi.useFakeTimers();
  auth.can.mockImplementation(
    (key) => key !== 'settings.manage' || auth.settingsAllowed,
  );
  request.mockResolvedValue(snapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('私聊任务'));
  auth.settingsAllowed = false;
  await nextTick();
  expect(text()).toContain('当前账号无运行设置权限');
  expect(text()).not.toContain('私聊任务');
  expect(text()).not.toContain('保存节点与通知参数');
  await vi.advanceTimersByTimeAsync(15_000);
  expect(request).toHaveBeenCalledOnce();
  auth.settingsAllowed = true;
  await vi.waitFor(() => expect(text()).toContain('私聊任务'));
  expect(request).toHaveBeenCalledTimes(2);
  expect(writes()).toHaveLength(0);
});

it('切换操作员后忽略上一位管理员迟到的状态与参数权限', async () => {
  let finish!: (result: ReturnType<typeof snapshot>) => void;
  request
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    )
    .mockResolvedValue(snapshot({ can_manage: false }));
  await mount();
  auth.session.user.id = 'readonly';
  await vi.waitFor(() => expect(text()).toContain('只读模式'));
  expect(request.mock.calls[0]?.[0].signal.aborted).toBe(true);
  finish(readySnapshot());
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(text()).not.toContain('任务正常');
  expect(text()).not.toContain('保存节点与通知参数');
  expect(text()).toContain('私聊任务');
  expect(writes()).toHaveLength(0);
});

it('心跳缺失显示未知，主动关闭的任务显示无需调度', async () => {
  const response = readySnapshot();
  const [polling, delivery] = response.data.workers;
  if (!polling || !delivery) throw new Error('缺少测试任务');
  polling.heartbeat_at = null;
  response.data.workers[1] = {
    ...delivery,
    required: false,
    state: 'stopped',
    heartbeat_at: null,
    detail: '私聊队列已关闭',
  };
  request
    .mockResolvedValueOnce(response)
    .mockResolvedValueOnce(readySnapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('状态未知'));
  expect(text()).toContain('任务状态与心跳信息不一致');
  expect(text()).toContain('无需调度');
  expect(text()).toContain('私聊队列已关闭');
  button('刷新状态').click();
  await vi.waitFor(() => expect(text()).not.toContain('状态未知'));
  expect(text()).not.toContain('无需调度');
  expect(writes()).toHaveLength(0);
});

it('恢复标签页后不会沿用旧心跳，权限被拒时收起参数并能自动恢复', async () => {
  vi.useFakeTimers();
  const visibility = vi
    .spyOn(document, 'visibilityState', 'get')
    .mockReturnValue('visible');
  request
    .mockResolvedValueOnce(readySnapshot())
    .mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 403, data: {} },
    })
    .mockResolvedValue(snapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('任务正常'));
  visibility.mockReturnValue('hidden');
  document.dispatchEvent(new Event('visibilitychange'));
  await nextTick();
  expect(text()).not.toContain('任务正常');
  visibility.mockReturnValue('visible');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.waitFor(() => expect(text()).toContain('无法读取运行状态'));
  expect(text()).not.toContain('保存节点与通知参数');
  expect(text()).not.toContain('任务正常');
  await vi.advanceTimersByTimeAsync(5000);
  expect(text()).toContain('心跳已过期');
  expect(text()).not.toContain('无法读取运行状态');
});
