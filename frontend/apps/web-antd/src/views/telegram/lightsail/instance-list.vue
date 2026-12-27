<script setup lang="ts">
import type { TableColumnsType } from 'ant-design-vue';

import type {
  LightsailAction,
  LightsailInstance,
  LightsailOperation,
  LightsailOperationRecord,
  LightsailScope,
} from '#/api/lightsail';

import { computed, onBeforeUnmount, onMounted, shallowRef, watch } from 'vue';

import { Alert, Button, Card, Input, Modal, Table, Tag } from 'ant-design-vue';
import dayjs from 'dayjs';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  actOnLightsailInstance,
  getLightsailInstances,
  getLocalLightsailOperations,
  isUncertainWrite,
  lightsailRequestId,
  releaseLightsailOperation,
} from '#/api/lightsail';

import CreateInstanceModal from './create-instance-modal.vue';
import {
  canRelease,
  finished,
  operationStates,
  useLightsailOperations,
} from './use-lightsail-operations';

const props = defineProps<{ scope: LightsailScope }>();
const columns: TableColumnsType<LightsailInstance> = [
  { title: '实例 / 可用区', key: 'instance', width: 190 },
  { title: '状态', key: 'state', width: 108 },
  { title: '公网 / 私网 IP', key: 'ip', width: 164 },
  { title: '镜像 / 套餐', key: 'plan', width: 180 },
  { title: '创建时间', key: 'time', width: 162 },
  { title: '操作', key: 'actions', fixed: 'right', width: 166 },
];
const stateLabels: Record<string, string> = {
  pending: '启动中',
  rebooting: '重启中',
  running: '运行中',
  'shutting-down': '关闭中',
  starting: '启动中',
  stopped: '已停止',
  stopping: '停止中',
  terminated: '已终止',
};
const actions = {
  delete: {
    label: '删除',
    warning: '永久删除云端实例及其系统盘数据，无法撤销。请确认已备份重要数据。',
  },
  reboot: { label: '重启', warning: '重启会短暂中断服务。' },
  start: { label: '启动', warning: '启动后动态公网 IP 可能发生变化。' },
  stop: {
    label: '停止',
    warning: '服务将中断，动态公网 IP 可能变化，AWS 仍会计费。',
  },
};

const rows = shallowRef<LightsailInstance[]>([]);
const error = shallowRef('');
const localError = shallowRef('');
const loading = shallowRef(false);
const creating = shallowRef(false);
const releaseTarget = shallowRef<LightsailOperationRecord>();
const pending = shallowRef<{
  action: LightsailAction;
  row: LightsailInstance;
}>();
const confirmName = shallowRef('');
const saving = shallowRef(false);
const lifetime = new AbortController();
const {
  check,
  checking,
  lockedNames,
  notice,
  records,
  stop,
  sync,
  track,
  visibility,
} = useLightsailOperations(props.scope, reload);
const excludedNames = computed(() => [
  ...rows.value.map((row) => row.name),
  ...lockedNames.value,
]);
type Dispatch = Pick<
  LightsailOperationRecord,
  'action' | 'name' | 'request_id' | 'submitted_at'
>;
let dispatch: Dispatch | undefined;
let listRequest: AbortController | undefined;
let reloadOnReturn = false;

async function reload(localOnly = false) {
  if (lifetime.signal.aborted) return;
  if (visibility.value !== 'visible') {
    reloadOnReturn = true;
    return;
  }
  listRequest?.abort();
  const request = new AbortController();
  listRequest = request;
  loading.value = true;
  localError.value = '';
  try {
    if (!localOnly) {
      error.value = '';
      try {
        const result = await getLightsailInstances(props.scope, request.signal);
        if (request.signal.aborted) return;
        rows.value = result.instances;
        sync(result.operations);
        return;
      } catch (error_) {
        if (request.signal.aborted) return;
        rows.value = [];
        error.value = botApiErrorMessage(
          error_,
          '读取实例失败，请检查账号权限或稍后重试。',
        );
      }
    }
    // 凭据失效后仍可核实和解除本地占用，不再轮询 AWS 操作。
    stop();
    const result = await getLocalLightsailOperations(
      props.scope,
      request.signal,
    );
    if (request.signal.aborted) return;
    sync(result.operations);
    stop();
  } catch (error_) {
    if (request.signal.aborted) return;
    localError.value = botApiErrorMessage(
      error_,
      '读取本地操作失败，请刷新重试。',
    );
  } finally {
    if (!request.signal.aborted) loading.value = false;
  }
}

function available(state: string): LightsailAction[] {
  if (state === 'running') return ['stop', 'reboot', 'delete'];
  if (state === 'stopped') return ['start', 'delete'];
  return [];
}

function openAction(identity: string, action: LightsailAction) {
  const row = rows.value.find((item) => item.identity === identity);
  if (
    !row ||
    !identity ||
    !available(row.state).includes(action) ||
    loading.value ||
    lockedNames.value.includes(row.name) ||
    saving.value ||
    releaseTarget.value
  )
    return;
  confirmName.value = '';
  pending.value = { action, row };
}

const ready = computed(() => {
  const target = pending.value;
  return (
    !!target &&
    !loading.value &&
    !lockedNames.value.includes(target.row.name) &&
    rows.value.includes(target.row) &&
    (target.action !== 'delete' || confirmName.value === target.row.name)
  );
});

function finish(
  type: 'error' | 'info' | 'success' | 'warning',
  message: string,
) {
  if (lifetime.signal.aborted) return;
  dispatch = undefined;
  pending.value = undefined;
  releaseTarget.value = undefined;
  creating.value = false;
  saving.value = false;
  notice.value = { type, message };
  void reload(!!error.value);
}

function openRelease(row: LightsailOperationRecord) {
  if (saving.value || loading.value || checking.value || !canRelease(row))
    return;
  confirmName.value = '';
  releaseTarget.value = row;
}

const releaseReady = computed(() => {
  const row = releaseTarget.value;
  return (
    !!row &&
    !loading.value &&
    records.value.includes(row) &&
    canRelease(row) &&
    confirmName.value === row.name
  );
});

async function submitRelease() {
  const row = releaseTarget.value;
  if (!row || !releaseReady.value || saving.value || lifetime.signal.aborted)
    return;
  saving.value = true;
  stop();
  try {
    await releaseLightsailOperation(
      props.scope,
      row.request_id,
      confirmName.value,
    );
    if (lifetime.signal.aborted) return;
    sync([{ ...row, can_release: false, released: true }]);
    finish('success', `${row.name} 已解除本地占用，AWS 操作结果仍未知。`);
  } catch (error_) {
    finish(
      'warning',
      botApiErrorMessage(error_, '无法确认解除结果，请刷新实例核对。'),
    );
  }
}

function creatingInstance(request: Pick<Dispatch, 'name' | 'request_id'>) {
  stop();
  dispatch = {
    ...request,
    action: 'create',
    submitted_at: new Date().toISOString(),
  };
}

function uncertain(message: string) {
  if (!dispatch || lifetime.signal.aborted) return;
  track({ ...dispatch, operation_id: '', status: 'Unknown' });
  finish(
    'warning',
    `${message} 请先查询结果或在 AWS 控制台核对，避免重复提交。`,
  );
}

function submitted(result: LightsailOperation) {
  if (!dispatch || lifetime.signal.aborted) return;
  if (
    !result?.operation_id ||
    !Object.hasOwn(operationStates, result.status) ||
    result.status === 'Unknown'
  ) {
    uncertain('请求结果未知。');
    return;
  }
  const record = {
    ...dispatch,
    operation_id: result.operation_id,
    status: result.status,
  };
  track(record);
  const action =
    record.action === 'create' ? '创建' : actions[record.action].label;
  if (record.status === 'Failed') {
    finish('error', `${record.name} ${action}失败，请在 AWS 控制台核对原因。`);
  } else if (finished(record)) {
    finish('success', `${record.name} ${action}已完成。`);
  } else {
    finish(
      'info',
      `AWS 已受理${action}请求，正在查询 ${record.name} 的操作结果。`,
    );
  }
}

async function submit() {
  const target = pending.value;
  if (!target || !ready.value || saving.value || lifetime.signal.aborted)
    return;
  saving.value = true;
  stop();
  dispatch = {
    action: target.action,
    name: target.row.name,
    request_id: lightsailRequestId(),
    submitted_at: new Date().toISOString(),
  };
  try {
    submitted(
      await actOnLightsailInstance(
        props.scope,
        target.row,
        target.action,
        confirmName.value,
        dispatch.request_id,
      ),
    );
  } catch (error_) {
    if (isUncertainWrite(error_)) {
      uncertain(botApiErrorMessage(error_, '请求结果未知。'));
    } else {
      finish(
        'warning',
        botApiErrorMessage(error_, '提交失败，请核对最新实例信息。'),
      );
    }
  }
}

// 标签隐藏时丢弃在途的实例快照，只在恢复后补读被中断的查询。
watch(
  visibility,
  (state) => {
    if (state !== 'visible' && loading.value) {
      listRequest?.abort();
      loading.value = false;
      reloadOnReturn = true;
    } else if (state === 'visible' && reloadOnReturn) {
      reloadOnReturn = false;
      void reload(!!error.value);
    }
  },
  { flush: 'sync' },
);
onMounted(reload);
onBeforeUnmount(() => {
  lifetime.abort();
  listRequest?.abort();
});
</script>

<template>
  <Card class="mt-4">
    <template #title>
      <div class="management-toolbar">
        <h2>实例列表</h2>
        <div class="management-toolbar-actions">
          <Button
            :loading="loading"
            :disabled="saving || creating || !!pending || !!releaseTarget"
            @click="reload()"
          >
            刷新实例
          </Button>
          <Button
            type="primary"
            :disabled="
              loading ||
              !!error ||
              saving ||
              creating ||
              !!pending ||
              !!releaseTarget
            "
            @click="creating = true"
          >
            新建实例
          </Button>
        </div>
      </div>
    </template>
    <Alert
      v-if="notice"
      :type="notice.type"
      :message="notice.message"
      class="mb-3 break-all"
      show-icon
      closable
      @close="notice = undefined"
    />
    <Alert v-if="error" type="error" :message="error" show-icon />
    <Table
      v-else
      aria-label="光帆实例列表"
      :columns="columns"
      :data-source="rows"
      :loading="loading"
      :locale="{ emptyText: loading ? '正在加载…' : '该区域暂无实例' }"
      :pagination="{
        defaultPageSize: 20,
        hideOnSinglePage: true,
        showSizeChanger: true,
      }"
      :scroll="{ x: 970 }"
      row-key="identity"
    >
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'instance'">
          <strong class="break-all">{{ record.name }}</strong>
          <small>{{ record.zone }}</small>
        </template>
        <template v-else-if="column.key === 'state'">
          <Tag
            :color="
              record.state === 'running'
                ? 'success'
                : record.state === 'stopped'
                  ? 'default'
                  : 'processing'
            "
          >
            {{ stateLabels[record.state] || record.state || '未知' }}
          </Tag>
        </template>
        <template v-else-if="column.key === 'ip'">
          {{ record.public_ip || '—' }}
          <small>{{ record.private_ip || '—' }}</small>
        </template>
        <template v-else-if="column.key === 'plan'">
          <span class="break-all">{{ record.blueprint_id }}</span>
          <small>{{ record.bundle_id }}</small>
        </template>
        <template v-else-if="column.key === 'time'">
          {{
            record.created_at
              ? dayjs(record.created_at).format('YYYY-MM-DD HH:mm')
              : '—'
          }}
        </template>
        <template v-else-if="column.key === 'actions'">
          <Button
            v-for="action in available(record.state)"
            :key="action"
            type="link"
            size="small"
            :danger="action === 'delete'"
            :disabled="
              saving ||
              loading ||
              !!releaseTarget ||
              !record.identity ||
              lockedNames.includes(record.name)
            "
            @click="openAction(record.identity, action)"
          >
            {{ actions[action].label }}
          </Button>
          <span v-if="available(record.state).length === 0">—</span>
        </template>
      </template>
    </Table>
  </Card>

  <Card v-if="records.length > 0 || error" class="mt-4">
    <template #title>
      <div class="management-toolbar">
        <h2>最近操作</h2>
        <small>{{ scope.account.name }} · {{ scope.region }}</small>
        <Button
          v-if="error"
          :loading="loading"
          :disabled="saving || !!releaseTarget"
          @click="reload(true)"
        >
          刷新本地记录
        </Button>
      </div>
    </template>
    <Alert v-if="localError" :message="localError" type="warning" show-icon />
    <small v-else-if="error">
      仅显示本地记录。请先到 AWS 控制台核实，等待期结束后刷新本地记录。
    </small>
    <ol class="m-0 list-none p-0" aria-label="最近操作">
      <li
        v-for="record in records"
        :key="record.request_id"
        class="operation-row"
      >
        <div class="min-w-0">
          <strong class="break-all">{{ record.name }}</strong>
          <small>
            {{
              record.action === 'create' ? '创建' : actions[record.action].label
            }}
            · {{ dayjs(record.submitted_at).format('YYYY-MM-DD HH:mm:ss') }}
          </small>
        </div>
        <div class="min-w-0 text-sm">
          <small>请求编号 · {{ record.request_id }}</small>
          <small v-if="record.operation_id">
            AWS 操作编号 · {{ record.operation_id }}
          </small>
        </div>
        <div class="flex flex-wrap items-center gap-1">
          <Tag :color="operationStates[record.status][1]">
            {{ operationStates[record.status][0] }}
          </Tag>
          <Tag v-if="record.status === 'Unknown' && record.released === true">
            已解除占用
          </Tag>
          <Button
            v-else-if="!error && !finished(record)"
            size="small"
            type="link"
            :loading="checking === record.request_id"
            :disabled="
              !!checking || saving || creating || !!pending || !!releaseTarget
            "
            @click="check(record)"
          >
            查询结果
          </Button>
          <Button
            v-if="canRelease(record)"
            size="small"
            type="link"
            danger
            :disabled="
              loading ||
              !!localError ||
              !!checking ||
              saving ||
              creating ||
              !!pending ||
              !!releaseTarget
            "
            @click="openRelease(record)"
          >
            解除占用
          </Button>
        </div>
      </li>
    </ol>
  </Card>

  <CreateInstanceModal
    v-if="creating"
    :scope="scope"
    :excluded-names="excludedNames"
    @cancel="creating = false"
    @dispatch="creatingInstance"
    @submitted="submitted"
    @uncertain="uncertain"
  />
  <Modal
    v-if="releaseTarget"
    open
    title="解除本地占用"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="false"
    cancel-text="取消"
    ok-text="确认解除"
    :ok-button-props="{ danger: true, disabled: !releaseReady }"
    :cancel-button-props="{ disabled: saving }"
    :confirm-loading="saving"
    @cancel="!saving && (releaseTarget = undefined)"
    @ok="submitRelease"
  >
    <div class="grid gap-3 py-2">
      <p class="break-all">
        {{ scope.account.name }} · #{{ scope.account.id }} / {{ scope.region }}
      </p>
      <strong class="break-all">
        {{
          releaseTarget.action === 'create'
            ? '创建'
            : actions[releaseTarget.action].label
        }}
        · {{ releaseTarget.name }}
      </strong>
      <small>请求编号 · {{ releaseTarget.request_id }}</small>
      <Alert
        type="warning"
        message="仅解除本地占用，不会重发或取消 AWS 操作。"
        description="请先在 AWS 控制台核实原请求已结束或未执行。若仍在处理中，解除后再次提交可能产生重复操作或费用。"
        show-icon
      />
      <label class="grid gap-1">
        已在 AWS 控制台核实，输入完整实例名称以确认解除
        <Input
          v-model:value="confirmName"
          :disabled="saving"
          aria-label="解除占用实例名称"
          autocomplete="off"
        />
      </label>
    </div>
  </Modal>
  <Modal
    v-if="pending"
    open
    :title="`${actions[pending.action].label}实例`"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="false"
    cancel-text="取消"
    :ok-text="`确认${actions[pending.action].label}`"
    :ok-button-props="{ danger: pending.action === 'delete', disabled: !ready }"
    :cancel-button-props="{ disabled: saving }"
    :confirm-loading="saving"
    @cancel="!saving && (pending = undefined)"
    @ok="submit"
  >
    <div class="grid gap-3 py-2">
      <p class="break-all">
        {{ scope.account.name }} · #{{ scope.account.id }} / {{ scope.region }}
      </p>
      <strong class="break-all">
        {{ pending.row.name }} ·
        {{ pending.row.public_ip || pending.row.zone }}
      </strong>
      <Alert
        type="warning"
        :message="actions[pending.action].warning"
        show-icon
      />
      <label v-if="pending.action === 'delete'" class="grid gap-1">
        输入完整实例名称以确认删除
        <Input
          v-model:value="confirmName"
          :disabled="saving"
          aria-label="确认实例名称"
          autocomplete="off"
        />
      </label>
    </div>
  </Modal>
</template>

<style scoped>
.operation-row {
  display: grid;
  grid-template-columns: minmax(150px, 1fr) minmax(200px, 2fr) 240px;
  gap: 12px;
  align-items: center;
  padding-block: 12px;
}

.operation-row + .operation-row {
  border-top: 1px solid var(--ant-color-border-secondary, #80808035);
}

@media (max-width: 820px) {
  .operation-row {
    grid-template-columns: 1fr;
    gap: 6px;
  }
}

small {
  display: block;
  color: var(--bot-muted);
  font-size: 0.8125rem;
  overflow-wrap: anywhere;
}
</style>
