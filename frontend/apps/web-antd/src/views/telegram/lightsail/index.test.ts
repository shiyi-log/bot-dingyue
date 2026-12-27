import type {
  LightsailAccount,
  LightsailInstance,
  LightsailOperationRecord,
} from '#/api/lightsail';

import { createApp, nextTick, shallowRef } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { afterEach, assert, expect, it, vi } from 'vitest';

import {
  button,
  choose,
  click,
  input,
} from '../commerce/commerce-test-helpers';
import Lightsail from './index.vue';
import { pendingResponse } from './pending-response';

const request = vi.hoisted(() => vi.fn());
const allowed = shallowRef(true);
const enabledModule = shallowRef(true);
const settingsAccess = shallowRef(false);
const live = vi.hoisted(() => vi.fn());
vi.mock('#/api/network-control', () => ({ getNetworkControlsApi: live }));
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (code: string) =>
      allowed.value &&
      (code === 'lightsail.manage' ||
        (settingsAccess.value && code === 'settings.manage')),
    moduleEnabled: (key: string) =>
      enabledModule.value && ['lightsail', 'settings'].includes(key),
    session: { user: { id: '3' } },
  }),
}));

const account: LightsailAccount = {
  access_key_hint: '••••1234',
  enabled: true,
  id: 2,
  name: '甲',
  region: 'us-east-1',
  updated_at: '',
  version: 5,
};
const other = { ...account, id: 8, name: '乙', version: 7 };
const instance: LightsailInstance = {
  name: 'web-01',
  state: 'running',
  identity: 'a'.repeat(64),
  zone: 'us-east-1a',
  blueprint_id: 'test',
  bundle_id: 'small',
  created_at: '',
  private_ip: '',
  public_ip: '192.0.2.1',
};
const path = '/lightsail/accounts/';
const directory = (accounts = [account, other], network_enabled = true) => ({
  data: { accounts, network_enabled, regions: ['ap-southeast-1', 'us-east-1'] },
});
const list = (...instances: LightsailInstance[]) => ({ data: { instances } });
const body = () => document.body.textContent;
const writes = () => request.mock.calls.filter(([config]) => config.method);
const operationReads = () =>
  request.mock.calls.filter(([config]) => config.url.includes('/operations/'));
const operation = (
  changes: Partial<LightsailOperationRecord> = {},
): LightsailOperationRecord => ({
  action: 'start',
  name: instance.name,
  operation_id: 'op-01',
  request_id: '00000000-0000-4000-8000-000000000001',
  status: 'Started',
  submitted_at: new Date().toISOString(),
  ...changes,
});
const accessKey = 'SYNTHETICKEY'.repeat(2);
const secretKey = 'fake'.repeat(10);
let unmount: () => void;

function mount(enabled = true) {
  allowed.value = enabled;
  const app = createApp(Lightsail);
  if (settingsAccess.value) {
    app.use(
      createRouter({
        history: createMemoryHistory(),
        routes: [{ path: '/', alias: '/admin/settings', component: Lightsail }],
      }),
    );
  }
  const host = document.createElement('div');
  document.body.append(host);
  app.mount(host);
  unmount = () => app.unmount();
}

afterEach(() => {
  unmount();
  enabledModule.value = true;
  settingsAccess.value = false;
  live.mockReset();
  request.mockReset();
  vi.restoreAllMocks();
  vi.useRealTimers();
  document.body.replaceChildren();
});

it('未绑定账号时展示接入和权限引导，不发起云端请求', async () => {
  request.mockResolvedValueOnce(directory([]));
  mount();
  await vi.waitFor(() => expect(body()).toContain('还没有 AWS 账号'));
  for (const label of [
    '创建服务器',
    '启动与停止',
    '删除服务器',
    'lightsail:GetOperation',
  ]) {
    expect(body()).toContain(label);
  }
  expect(button('添加账号')).toBeDefined();
  expect(button('新建实例')).toBeUndefined();
  expect(request).toHaveBeenCalledTimes(1);
  expect(writes()).toHaveLength(0);
});

it(
  '无权限时不请求，撤权时清空实例和待确认操作',
  { timeout: 15_000 },
  async () => {
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce(list(instance));
    mount(false);
    expect(request).not.toHaveBeenCalled();
    allowed.value = true;
    await click('重启');
    const confirm = button('确认重启');
    assert(confirm);
    allowed.value = false;
    await nextTick();
    confirm.click();
    expect(body()).not.toContain(instance.name);
    expect(writes()).toHaveLength(0);
  },
);

it(
  '停用光帆模块会清除密钥表单，再次开启后重新加载',
  { timeout: 15_000 },
  async () => {
    request.mockResolvedValue(directory([], false));
    mount();
    await vi.waitFor(() => expect(body()).toContain('AWS 光帆联网已关闭'));
    expect(body()).toContain('请联系管理员核对 AWS 光帆联网配置');
    expect(body()).not.toContain('ENABLE_AWS_LIGHTSAIL_NETWORK');
    expect(
      document.querySelector('a[href="/admin/settings?tab=network"]'),
    ).toBeNull();
    await click('添加账号');
    await input('Secret Access Key', secretKey);
    enabledModule.value = false;
    await nextTick();
    expect(button('保存账号')).toBeUndefined();
    enabledModule.value = true;
    await click('添加账号');
    expect(
      document.querySelector<HTMLInputElement>(
        '[aria-label="Secret Access Key"]',
      )?.value,
    ).toBe('');
    expect(request).toHaveBeenCalledTimes(2);
  },
);

it('网络许可变化时刷新当前实例入口，关闭后立即撤下实例操作', async () => {
  settingsAccess.value = true;
  request
    .mockResolvedValueOnce(directory([account], false))
    .mockResolvedValueOnce(list(instance));
  live
    .mockResolvedValueOnce({
      networks: [{ key: 'aws_lightsail', enabled: true }],
    })
    .mockResolvedValue({
      networks: [{ key: 'aws_lightsail', enabled: false }],
    });
  const visibility = vi
    .spyOn(document, 'visibilityState', 'get')
    .mockReturnValue('visible');
  try {
    mount();
    await vi.waitFor(() => expect(body()).toContain(instance.name));
    visibility.mockReturnValue('hidden');
    document.dispatchEvent(new Event('visibilitychange'));
    visibility.mockReturnValue('visible');
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.waitFor(() => expect(body()).toContain('AWS 光帆联网已关闭'));
    expect(body()).toContain('请联系管理员核对 AWS 光帆联网配置');
    expect(
      document.querySelector('a[href="/admin/settings?tab=network"]'),
    ).toBeNull();
    expect(button('重启')).toBeUndefined();
    expect(request).toHaveBeenCalledTimes(2);
    expect(writes()).toHaveLength(0);
  } finally {
    visibility.mockRestore();
  }
});

it(
  '禁网时也能添加账号，验证密钥对，保存后不再回显',
  { timeout: 15_000 },
  async () => {
    request
      .mockResolvedValueOnce(directory([], false))
      .mockResolvedValueOnce({ data: account })
      .mockResolvedValueOnce(directory([account], false));
    mount();
    await click('添加账号');
    await input('账号名称', account.name);
    await input('Access Key ID', accessKey);
    await click('保存账号');
    expect(body()).toContain('请同时填写');
    await input('Secret Access Key', secretKey);
    await click('保存账号');
    expect(writes()[0]?.[0]).toMatchObject({
      url: path,
      method: 'POST',
      data: {
        name: account.name,
        access_key_id: accessKey,
        secret_access_key: secretKey,
        region: 'ap-southeast-1',
        enabled: true,
      },
    });
    await click('编辑账号');
    for (const key of ['Access Key ID', 'Secret Access Key']) {
      expect(
        document.querySelector<HTMLInputElement>(`[aria-label="${key}"]`)
          ?.value,
      ).toBe('');
    }
    expect(body()).not.toContain(secretKey);
    expect(request).toHaveBeenCalledTimes(3);
  },
);

it(
  '保留原密钥，编辑只发送变化项和原版本，停用的账号无法请求 AWS',
  { timeout: 15_000 },
  async () => {
    const disabled = { ...account, version: 6, enabled: false };
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce(list(instance))
      .mockResolvedValueOnce({ data: disabled })
      .mockResolvedValueOnce(directory([disabled, other]));
    mount();
    await click('编辑账号');
    document
      .querySelector<HTMLButtonElement>('[aria-label="启用账号"]')!
      .click();
    await nextTick();
    await click('保存账号');
    await vi.waitFor(() => expect(body()).toContain('此账号已停用'));
    expect(writes()[0]?.[0]).toMatchObject({
      url: `${path}2/`,
      method: 'PATCH',
    });
    expect(writes()[0]?.[0].data).toEqual({ enabled: false, version: 5 });
    expect(request).toHaveBeenCalledTimes(4);
    expect(button('新建实例')).toBeUndefined();
  },
);

it(
  '移除本地账号需二次确认，只发带版本的账号删除请求',
  { timeout: 15_000 },
  async () => {
    request
      .mockResolvedValueOnce(directory([account], false))
      .mockResolvedValueOnce({ data: null })
      .mockResolvedValueOnce(directory([]));
    mount();
    await click('编辑账号');
    await click('移除本地账号');
    expect(body()).toContain('云端实例会继续运行和计费');
    expect(writes()).toHaveLength(0);
    await click('确认移除');
    expect(writes()[0]?.[0]).toMatchObject({
      url: `${path}2/`,
      method: 'DELETE',
      params: { version: 5 },
    });
    await vi.waitFor(() => expect(body()).toContain('还没有 AWS 账号'));
  },
);

it(
  '账号和区域切换隔离迟到的响应，停止请求只发给当前目标',
  { timeout: 15_000 },
  async () => {
    const original = pendingResponse();
    const previous = pendingResponse();
    const target = { ...instance, name: 'web-03', identity: 'b'.repeat(64) };
    request
      .mockResolvedValueOnce(directory())
      .mockReturnValueOnce(original.promise)
      .mockReturnValueOnce(previous.promise)
      .mockResolvedValueOnce(list(target))
      .mockResolvedValueOnce({
        data: { operation_id: 'test-operation', status: 'Started' },
      })
      .mockResolvedValueOnce(list({ ...target, state: 'stopping' }));
    mount();
    await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2));
    await choose('AWS 账号', '乙 · ••••1234');
    await choose('AWS 区域', 'ap-southeast-1');
    await vi.waitFor(() => expect(body()).toContain(target.name));
    previous.resolve(list({ ...instance, name: 'web-02' }));
    original.resolve(list(instance));
    await nextTick();
    await click('停止');
    expect(body()).not.toMatch(/web-0[12]/u);
    await click('确认停止');
    expect(writes()[0]?.[0]).toMatchObject({
      url: `${path}8/actions/`,
      method: 'POST',
      data: {
        version: 7,
        region: 'ap-southeast-1',
        confirm: true,
        action: 'stop',
        name: target.name,
        identity: target.identity,
      },
    });
    expect(writes()[0]?.[0].data).not.toHaveProperty('confirm_name');
    await vi.waitFor(() => expect(body()).toContain('停止中'));
    expect(body()).toContain('已受理');
    expect(button('启动')).toBeUndefined();
    expect(button('重启')).toBeUndefined();
  },
);

it(
  '删除实例必须精确输入名称，双击只发一次，超时只重读',
  { timeout: 15_000 },
  async () => {
    const write = pendingResponse();
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce(list(instance))
      .mockReturnValueOnce(write.promise)
      .mockResolvedValueOnce(list());
    mount();
    await click('删除');
    await input('确认实例名称', 'Web-01');
    expect(button('确认删除')?.disabled).toBe(true);
    await input('确认实例名称', instance.name);
    const confirm = button('确认删除');
    assert(confirm);
    confirm.click();
    confirm.click();
    await nextTick();
    expect(writes()).toHaveLength(1);
    expect(writes()[0]?.[0]).toMatchObject({
      url: `${path}2/actions/`,
      data: {
        version: 5,
        region: account.region,
        action: 'delete',
        confirm: true,
        name: instance.name,
        confirm_name: instance.name,
        identity: instance.identity,
        request_id: expect.stringMatching(/^[a-f0-9-]{36}$/u),
      },
    });
    write.reject(new Error('模拟中断'));
    await vi.waitFor(() => expect(body()).toContain('该区域暂无实例'));
    expect(body()).toContain('结果未知');
    const requestId = writes()[0]![0].data.request_id;
    request.mockResolvedValueOnce({
      data: operation({
        action: 'delete',
        operation_id: '',
        request_id: requestId,
        status: 'Unknown',
      }),
    });
    await click('查询结果');
    expect(operationReads()[0]![0].url).toBe(
      `${path}2/operations/${requestId}/`,
    );
    expect(body()).toContain('结果未知');
    expect(writes()).toHaveLength(1);
  },
);

it.each([
  { action: 'start', label: '启动', state: 'stopped', result: 'running' },
  { action: 'stop', label: '停止', state: 'running', result: 'stopped' },
  { action: 'delete', label: '删除', state: 'stopped', result: '' },
] as const)(
  '$label 使用原请求编号查证，终态自动刷新实例且不重发写请求',
  { timeout: 15_000 },
  async ({ action, label, state, result }) => {
    const current = { ...instance, state };
    const check = pendingResponse();
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce(list(current))
      .mockResolvedValueOnce({
        data: { operation_id: 'op-01', status: 'Started' },
      })
      .mockResolvedValueOnce(list(current))
      .mockReturnValueOnce(check.promise)
      .mockResolvedValueOnce(
        result ? list({ ...instance, state: result }) : list(),
      );
    mount();
    await click(label);
    if (action === 'delete') await input('确认实例名称', current.name);
    await click(`确认${label}`);
    await vi.waitFor(() => expect(body()).toContain('最近操作'));
    expect(writes()).toHaveLength(1);
    const write = writes()[0]![0];
    expect(write).toMatchObject({
      method: 'POST',
      url: `${path}2/actions/`,
      data: {
        action,
        confirm: true,
        identity: current.identity,
        name: current.name,
        region: account.region,
        version: account.version,
      },
    });
    if (action === 'delete') expect(write.data.confirm_name).toBe(current.name);
    expect(body()).toContain('处理中');
    expect(button(label)?.disabled).not.toBe(false);
    await click('查询结果');
    expect(operationReads()).toHaveLength(1);
    expect(operationReads()[0]![0]).toMatchObject({
      url: `${path}2/operations/${write.data.request_id}/`,
      params: { region: account.region, version: account.version },
    });
    check.resolve({
      data: operation({
        action,
        request_id: write.data.request_id,
        status: 'Completed',
      }),
    });
    await vi.waitFor(() => expect(body()).toContain('已完成'));
    const expectedState = {
      '': '该区域暂无实例',
      running: '运行中',
      stopped: '已停止',
    };
    await vi.waitFor(() => expect(body()).toContain(expectedState[result]));
    expect(button('查询结果')).toBeUndefined();
    expect(writes()).toHaveLength(1);
  },
);

it('创建受理后按原编号查询并显示新实例', { timeout: 15_000 }, async () => {
  const catalog = {
    blueprints: [
      { id: 'linux', name: 'Linux', platform: 'LINUX_UNIX', min_power: 1 },
    ],
    bundles: [
      {
        id: 'small',
        price: 7,
        cpu: 2,
        ram_gb: 1,
        disk_gb: 40,
        transfer_gb: 2048,
        platforms: ['LINUX_UNIX'],
        power: 1,
      },
    ],
    zones: [instance.zone],
  };
  request
    .mockResolvedValueOnce(directory())
    .mockResolvedValueOnce(list())
    .mockResolvedValueOnce({ data: catalog })
    .mockResolvedValueOnce({
      data: { operation_id: 'op-01', status: 'Started' },
    })
    .mockResolvedValueOnce(list());
  mount();
  await click('新建实例');
  await vi.waitFor(() => expect(button('核对配置与费用')).toBeDefined());
  await input('实例名称', instance.name);
  await choose('镜像', 'Linux · linux');
  await choose('双栈套餐', '7 美元/月 · 2 vCPU · 1 GB 内存 · 40 GB 磁盘');
  await click('核对配置与费用');
  document.querySelector<HTMLInputElement>('input[type=checkbox]')!.click();
  await click('确认创建');
  await vi.waitFor(() => expect(body()).toContain('最近操作'));
  const write = writes()[0]![0];
  expect(write.url).toBe(`${path}2/instances/`);
  request
    .mockResolvedValueOnce({
      data: operation({
        action: 'create',
        request_id: write.data.request_id,
        status: 'Succeeded',
      }),
    })
    .mockResolvedValueOnce(list(instance));
  await click('查询结果');
  expect(operationReads()[0]![0].url).toBe(
    `${path}2/operations/${write.data.request_id}/`,
  );
  await vi.waitFor(() => expect(body()).toContain(instance.public_ip));
  expect(body()).toContain('已完成');
  expect(writes()).toHaveLength(1);
});

it(
  '刷新页面后从最近操作恢复只读查询，进行中不重叠，失败终态停止轮询',
  { timeout: 15_000 },
  async () => {
    vi.useFakeTimers();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    const recent = operation();
    const check = pendingResponse();
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce({
        data: { instances: [], operations: [recent] },
      })
      .mockReturnValueOnce(check.promise)
      .mockResolvedValueOnce(list());
    mount();
    await vi.advanceTimersByTimeAsync(0);
    expect(body()).toContain('处理中');
    await vi.advanceTimersByTimeAsync(4999);
    expect(operationReads()).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(1);
    expect(operationReads()).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(operationReads()).toHaveLength(1);
    check.resolve({ data: { ...recent, status: 'Failed' } });
    await vi.advanceTimersByTimeAsync(30_000);
    expect(body()).toContain('失败');
    expect(button('查询结果')).toBeUndefined();
    expect(operationReads()).toHaveLength(1);
    expect(writes()).toHaveLength(0);
  },
);

it(
  '隐藏页面暂停自动查询，恢复后仅查询十二次，允许再手动查证',
  { timeout: 15_000 },
  async () => {
    vi.useFakeTimers();
    const visibility = vi
      .spyOn(document, 'visibilityState', 'get')
      .mockReturnValue('visible');
    const recent = operation();
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce({
        data: { instances: [], operations: [recent] },
      })
      .mockResolvedValue({ data: recent });
    mount();
    await vi.advanceTimersByTimeAsync(0);
    visibility.mockReturnValue('hidden');
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(10_000);
    expect(operationReads()).toHaveLength(0);
    visibility.mockReturnValue('visible');
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(75_000);
    expect(operationReads()).toHaveLength(12);
    await click('查询结果');
    expect(operationReads()).toHaveLength(13);
    expect(writes()).toHaveLength(0);
  },
);

it(
  '其他同名请求的成功回执不能将当前操作标记为完成',
  { timeout: 15_000 },
  async () => {
    const recent = operation();
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce({
        data: { instances: [], operations: [recent] },
      })
      .mockResolvedValueOnce({
        data: {
          ...recent,
          operation_id: 'other-operation',
          status: 'Succeeded',
        },
      });
    mount();
    await click('查询结果');
    await vi.waitFor(() => expect(body()).toContain('AWS 控制台'));
    expect(body()).not.toContain('已完成');
    expect(request).toHaveBeenCalledTimes(3);
    expect(writes()).toHaveLength(0);
  },
);

it(
  '查询过程中切换账号会取消旧请求，忽略迟到的完成状态',
  { timeout: 15_000 },
  async () => {
    const recent = operation();
    const check = pendingResponse();
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce({
        data: { instances: [], operations: [recent] },
      })
      .mockReturnValueOnce(check.promise)
      .mockResolvedValueOnce(list({ ...instance, name: 'web-02' }));
    mount();
    await click('查询结果');
    await choose('AWS 账号', '乙 · ••••1234');
    await vi.waitFor(() => expect(body()).toContain('web-02'));
    expect(operationReads()[0]![0].signal.aborted).toBe(true);
    check.resolve({ data: { ...recent, status: 'Completed' } });
    await nextTick();
    await nextTick();
    expect(body()).not.toContain('已完成');
    expect(body()).not.toContain(instance.name);
    expect(request).toHaveBeenCalledTimes(4);
    expect(writes()).toHaveLength(0);
  },
);

it(
  '读取失败与空结果分开显示，刷新后停止的实例只允许启动和删除',
  { timeout: 15_000 },
  async () => {
    request
      .mockRejectedValueOnce(new Error('模拟加载失败'))
      .mockResolvedValueOnce(directory())
      .mockRejectedValueOnce(new Error('模拟加载失败'))
      .mockResolvedValueOnce({ data: { operations: [] } })
      .mockResolvedValueOnce(list({ ...instance, state: 'stopped' }));
    mount();
    await click('重试');
    await vi.waitFor(() => expect(body()).toContain('读取实例失败'));
    expect(body()).not.toContain('该区域暂无实例');
    await click('刷新实例');
    await vi.waitFor(() => expect(button('启动')).toBeDefined());
    expect(button('停止')).toBeUndefined();
    expect(button('重启')).toBeUndefined();
    expect(button('删除')).toBeDefined();
  },
);

const unknown = (changes: Partial<LightsailOperationRecord> = {}) =>
  operation({
    can_release: true,
    operation_id: '',
    released: false,
    status: 'Unknown',
    submitted_at: new Date(Date.now() - 180_000).toISOString(),
    ...changes,
  });

it(
  'AWS 认证失败后可刷新本地记录并解除到期占用，全程不再请求 AWS',
  { timeout: 30_000 },
  async () => {
    const row = unknown();
    const local = (record: LightsailOperationRecord) => ({
      data: { operations: [record] },
    });
    request
      .mockResolvedValueOnce(directory())
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: { status: 403, data: { detail: 'AWS 凭据无效' } },
      })
      .mockResolvedValueOnce(local({ ...row, can_release: false }))
      .mockResolvedValueOnce(local(row))
      .mockResolvedValueOnce({ status: 204 })
      .mockResolvedValueOnce(
        local({ ...row, can_release: false, released: true }),
      );
    mount();
    await vi.waitFor(() => expect(body()).toContain(row.request_id));
    expect(body()).toContain('AWS 凭据无效');
    expect(button('解除占用')).toBeUndefined();
    expect(button('查询结果')).toBeUndefined();
    await click('刷新本地记录');
    await click('解除占用');
    await input('解除占用实例名称', row.name);
    await click('确认解除');
    await vi.waitFor(() => expect(body()).toContain('已解除占用'));
    expect(writes()).toHaveLength(1);
    expect(request).toHaveBeenCalledTimes(6);
    for (const index of [2, 3, 5]) {
      expect(request.mock.calls[index]![0]).toMatchObject({
        url: `${path}2/operations/`,
        params: { region: account.region, version: account.version },
      });
    }
  },
);

function withOperations(...operations: LightsailOperationRecord[]) {
  return { data: { instances: [instance], operations } };
}

it(
  '已过期的未知操作仍占用实例，完整输入后双击只解除一次且不调用云端操作',
  { timeout: 30_000 },
  async () => {
    const row = unknown();
    const pending = pendingResponse();
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce(withOperations(row))
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce(
        withOperations({ ...row, released: true, can_release: false }),
      );
    mount();
    await click('解除占用');
    expect(body()).toContain('仅解除本地占用，不会重发或取消 AWS 操作');
    expect(body()).toContain('AWS 控制台');
    await input('解除占用实例名称', 'Web-01');
    expect(button('确认解除')?.disabled).toBe(true);
    expect(writes()).toHaveLength(0);
    await input('解除占用实例名称', row.name);
    const confirm = button('确认解除');
    assert(confirm);
    confirm.click();
    confirm.click();
    await nextTick();
    expect(writes()).toHaveLength(1);
    expect(writes()[0]![0]).toMatchObject({
      url: `${path}2/operations/${row.request_id}/release/`,
      method: 'POST',
    });
    expect(writes()[0]![0].data).toEqual({
      confirm_name: row.name,
      confirm: true,
      region: account.region,
      version: account.version,
    });
    pending.resolve({ data: undefined, status: 204 });
    await vi.waitFor(() => expect(button('停止')?.disabled).toBe(false));
    expect(body()).toContain('结果未知');
    expect(body()).toContain('已解除占用');
    expect(button('解除占用')).toBeUndefined();
    expect(request).toHaveBeenCalledTimes(4);
    expect(writes()).toHaveLength(1);
  },
);

it(
  '不允许自行按时间解锁或解除已知操作，超过五条仍可核对未知回执',
  { timeout: 30_000 },
  async () => {
    const row = unknown({ can_release: false });
    const known = Array.from({ length: 5 }, (_, index) =>
      operation({
        request_id: `request-${index}`,
        name: `other-${index}`,
        status: 'Succeeded',
        can_release: true,
      }),
    );
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce(withOperations(...known, row))
      .mockResolvedValueOnce({ data: { ...row, can_release: true } });
    mount();
    await vi.waitFor(() => expect(body()).toContain(row.request_id));
    expect(button('停止')?.disabled).toBe(true);
    expect(button('解除占用')).toBeUndefined();
    await click('查询结果');
    await vi.waitFor(() => expect(button('解除占用')).toBeDefined());
    expect(button('停止')?.disabled).toBe(true);
    expect(writes()).toHaveLength(0);
  },
);

it(
  '解除占用冲突显示后端原因，并重新读取结果',
  { timeout: 30_000 },
  async () => {
    const row = unknown();
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce(withOperations(row))
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: { status: 409, data: { detail: '该请求已收到云端回执。' } },
      })
      .mockResolvedValueOnce(withOperations(operation()));
    mount();
    await click('解除占用');
    await input('解除占用实例名称', row.name);
    await click('确认解除');
    await vi.waitFor(() => expect(body()).toContain('该请求已收到云端回执。'));
    expect(button('解除占用')).toBeUndefined();
    expect(button('停止')?.disabled).toBe(true);
    expect(writes()).toHaveLength(1);
  },
);

it(
  '切换区域后忽略原账号区域解除占用的迟到响应',
  { timeout: 30_000 },
  async () => {
    const row = unknown();
    const pending = pendingResponse();
    request
      .mockResolvedValueOnce(directory())
      .mockResolvedValueOnce(withOperations(row))
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce(list({ ...instance, name: 'web-new' }));
    mount();
    await click('解除占用');
    await input('解除占用实例名称', row.name);
    await click('确认解除');
    await choose('AWS 区域', 'ap-southeast-1');
    await vi.waitFor(() => expect(body()).toContain('web-new'));
    pending.resolve({ data: undefined, status: 204 });
    await nextTick();
    await nextTick();
    expect(body()).not.toContain('已解除');
    expect(body()).not.toContain(row.name);
    expect(request).toHaveBeenCalledTimes(4);
    expect(writes()).toHaveLength(1);
  },
);
