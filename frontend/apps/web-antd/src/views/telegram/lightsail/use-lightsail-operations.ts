import type { LightsailOperationRecord, LightsailScope } from '#/api/lightsail';

import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';

import { useDocumentVisibility } from '@vueuse/core';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { getLightsailOperation } from '#/api/lightsail';

export const operationStates = {
  Completed: ['已完成', 'success'],
  Failed: ['失败', 'error'],
  NotStarted: ['已受理', 'processing'],
  Started: ['处理中', 'processing'],
  Succeeded: ['已完成', 'success'],
  Unknown: ['结果未知', 'warning'],
} as const;

export function finished({ status }: LightsailOperationRecord) {
  return ['Completed', 'Failed', 'Succeeded'].includes(status);
}

function unresolved(row: LightsailOperationRecord) {
  return row.status === 'Unknown' && row.released !== true;
}

export function canRelease(row: LightsailOperationRecord) {
  return unresolved(row) && !row.operation_id && row.can_release === true;
}

const lockPeriod = 120_000;
const maxAttempts = 12;

// 父组件按账号、版本和区域重建实例列表，所有跟踪状态都只属于该次挂载。
export function useLightsailOperations(
  scope: LightsailScope,
  reload: () => Promise<void>,
) {
  const visibility = useDocumentVisibility();
  const records = shallowRef<LightsailOperationRecord[]>([]);
  const checking = shallowRef('');
  const notice = shallowRef<{
    message: string;
    type: 'error' | 'info' | 'success' | 'warning';
  }>();
  const now = shallowRef(Date.now());
  const lockedNames = computed(() =>
    records.value
      .filter((row) =>
        row.status === 'Unknown'
          ? unresolved(row)
          : !finished(row) && recent(row, now.value),
      )
      .map((row) => row.name),
  );

  let timer: ReturnType<typeof setTimeout> | undefined;
  let request: AbortController | undefined;
  let tracking = '';
  let attempts = 0;
  let disposed = false;

  function recent(row: LightsailOperationRecord, time: number) {
    const age = time - Date.parse(row.submitted_at);
    return age >= -lockPeriod && age < lockPeriod;
  }

  // 已有操作编号时，超过两分钟由后端核对云端状态。结果未知须显式解除。
  watch(records, (items, _, cleanup) => {
    now.value = Date.now();
    const release = items
      .filter(
        (row) =>
          row.status !== 'Unknown' && !finished(row) && recent(row, now.value),
      )
      .map((row) =>
        setTimeout(
          () => {
            now.value = Date.now();
          },
          Date.parse(row.submitted_at) + lockPeriod - now.value + 1,
        ),
      );
    cleanup(() => release.forEach((handle) => clearTimeout(handle)));
  });

  function cancel() {
    clearTimeout(timer);
    request?.abort();
    request = undefined;
    checking.value = '';
  }

  function stop() {
    tracking = '';
    cancel();
  }

  function schedule() {
    clearTimeout(timer);
    if (!tracking || request || visibility.value !== 'visible' || disposed)
      return;
    const current = records.value.find((row) => row.request_id === tracking);
    if (!current || finished(current) || current.status === 'Unknown') return;
    if (attempts >= maxAttempts) {
      notice.value = {
        message: `${current.name} 尚未完成，请稍后查询结果，避免重复提交。`,
        type: 'warning',
      };
      stop();
      return;
    }
    timer = setTimeout(() => void check(current, true), 5000);
  }

  function merge(items: LightsailOperationRecord[]) {
    const next = new Map(records.value.map((row) => [row.request_id, row]));
    for (const row of items) {
      const previous = next.get(row.request_id);
      if (
        !row.request_id ||
        !row.name ||
        !Number.isFinite(Date.parse(row.submitted_at)) ||
        !['create', 'delete', 'reboot', 'start', 'stop'].includes(row.action) ||
        !Object.hasOwn(operationStates, row.status) ||
        (!row.operation_id && row.status !== 'Unknown') ||
        (previous &&
          (previous.name !== row.name || previous.action !== row.action)) ||
        (previous?.operation_id &&
          row.operation_id &&
          previous.operation_id !== row.operation_id)
      ) {
        throw new BotApiError(502, '操作记录与当前请求不符，请刷新后核对。');
      }
      // 列表读与结果查询可能逆序返回，已确认的终态不能退回处理中。
      if (previous && finished(previous)) continue;
      if (previous?.operation_id && !row.operation_id) continue;
      if (previous?.released && row.status === 'Unknown') continue;
      next.set(row.request_id, row);
    }
    records.value = [...next.values()]
      .toSorted(
        (a, b) => Date.parse(b.submitted_at) - Date.parse(a.submitted_at),
      )
      // 等待人工核对的请求必须可见，不能被最近的五条操作挤出列表。
      .filter((row, index) => index < 5 || unresolved(row));
  }

  function sync(items: LightsailOperationRecord[] = []) {
    const initial = records.value.length === 0;
    merge(items);
    if (initial) {
      const current = records.value.find(
        (row) =>
          ['NotStarted', 'Started'].includes(row.status) &&
          recent(row, Date.now()),
      );
      if (current) {
        tracking = current.request_id;
        schedule();
      }
    } else if (
      tracking &&
      records.value.some((row) => row.request_id === tracking && finished(row))
    ) {
      stop();
      notice.value = undefined;
    }
  }

  function track(row: LightsailOperationRecord) {
    stop();
    merge([row]);
    if (finished(row) || row.status === 'Unknown') return;
    attempts = 0;
    tracking = row.request_id;
    schedule();
  }

  async function check(row: LightsailOperationRecord, auto = false) {
    if (disposed || request || visibility.value !== 'visible') return;
    clearTimeout(timer);
    if (auto) {
      attempts++;
    } else {
      tracking = row.request_id;
      attempts = 0;
    }
    const controller = new AbortController();
    request = controller;
    checking.value = row.request_id;
    try {
      const current = await getLightsailOperation(
        scope,
        row.request_id,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      if (
        current.request_id !== row.request_id ||
        (row.operation_id && !current.operation_id)
      ) {
        throw new Error('操作回执不匹配');
      }
      if (!records.value.some((item) => item.request_id === row.request_id)) {
        tracking = '';
        return;
      }
      merge([current]);
      if (finished(current)) {
        tracking = '';
        notice.value =
          current.status === 'Failed'
            ? {
                message: `${row.name} 操作失败，请在 AWS 控制台核对原因。`,
                type: 'error',
              }
            : {
                message: `${row.name} 操作已完成。`,
                type: 'success',
              };
        await reload();
      } else if (current.status === 'Unknown') {
        tracking = '';
        notice.value = {
          message: '请求结果未知，请在 AWS 控制台核对，避免重复操作。',
          type: 'warning',
        };
      } else {
        notice.value = {
          message: `${row.name} 操作处理中，正在自动查询结果。`,
          type: 'info',
        };
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      tracking = '';
      notice.value = {
        message: `${botApiErrorMessage(error, '暂时无法查询操作结果。')} 请核对 AWS 控制台，避免重复提交。`,
        type: 'warning',
      };
    } finally {
      if (!controller.signal.aborted) {
        checking.value = '';
        request = undefined;
        schedule();
      }
    }
  }

  watch(visibility, (state) => (state === 'visible' ? schedule() : cancel()), {
    flush: 'sync',
  });
  onBeforeUnmount(() => {
    disposed = true;
    stop();
  });

  return {
    check,
    checking,
    lockedNames,
    notice,
    records,
    stop,
    sync,
    track,
    visibility,
  };
}
