import type { NetworkControls } from '#/api/network-control';

import {
  computed,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  shallowRef,
  watch,
} from 'vue';

import { useDocumentVisibility, useIntervalFn } from '@vueuse/core';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { getNetworkControlsApi } from '#/api/network-control';
import { useAuthStore } from '#/store';

export function useNetworkControls() {
  const auth = useAuthStore();
  const active = shallowRef(false);
  const visibility = useDocumentVisibility();
  const allowed = computed(() => auth.can('settings.manage'));
  const visible = computed(
    () => active.value && visibility.value === 'visible' && allowed.value,
  );
  const snapshot = shallowRef<NetworkControls>();
  const loading = shallowRef(false);
  const loadError = shallowRef('');
  const refreshedAt = shallowRef('');
  const viewer = computed(() =>
    auth.session?.authenticated ? auth.session.user?.id : undefined,
  );
  const canManage = computed(
    () => !!snapshot.value?.can_manage && !!viewer.value && allowed.value,
  );
  let reading: AbortController | undefined;

  function stopReading() {
    reading?.abort();
    reading = undefined;
    loading.value = false;
  }

  async function refresh(background = false) {
    if (!visible.value || (background && reading)) return;
    stopReading();
    const request = new AbortController();
    reading = request;
    loading.value = !background;
    try {
      const data = await getNetworkControlsApi(request.signal);
      if (request.signal.aborted) return;
      snapshot.value = data;
      refreshedAt.value = new Date().toISOString();
      loadError.value = '';
    } catch (error) {
      if (request.signal.aborted) return;
      loadError.value = botApiErrorMessage(
        error,
        '暂时无法读取运行状态，请刷新重试。',
      );
      if (
        error instanceof BotApiError &&
        [401, 403].includes(error.status ?? 0)
      ) {
        snapshot.value = undefined;
      }
    } finally {
      if (reading === request) {
        reading = undefined;
        loading.value = false;
      }
    }
  }

  const timer = useIntervalFn(() => refresh(true), 5000, { immediate: false });
  watch(
    () => auth.resumeRevision,
    () => void refresh(),
  );
  watch(
    [viewer, allowed],
    ([, canRead], [, wasAllowed]) => {
      // 身份或权限改变时，不能沿用上一位操作员的任务状态或参数管理权限。
      stopReading();
      snapshot.value = undefined;
      refreshedAt.value = '';
      loadError.value = '';
      // 权限恢复会由 visible 统一重读，切换操作员但仍有权限时需要主动重读。
      if (canRead && wasAllowed) void refresh();
    },
    { flush: 'sync' },
  );
  watch(
    visible,
    (show) => {
      if (show) {
        timer.resume();
        void refresh();
      } else {
        timer.pause();
        stopReading();
        // 回到标签页后先读取新心跳，不能沿用休眠前的“运行中”。
        refreshedAt.value = '';
      }
    },
    { flush: 'sync' },
  );
  onMounted(() => {
    active.value = true;
  });
  onActivated(() => {
    active.value = true;
  });
  onDeactivated(() => {
    active.value = false;
  });
  onBeforeUnmount(() => {
    active.value = false;
    stopReading();
  });

  return {
    allowed,
    canManage,
    loading,
    loadError,
    refresh,
    refreshedAt,
    snapshot,
  };
}
