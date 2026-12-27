<script lang="ts" setup>
import type { EntityOption } from '../use-entity-options';

import type { CommerceCdkKind } from '#/api/commerce-cdks';
import type { CommerceProduct } from '#/api/commerce-products';
import type { RechargeBot } from '#/api/commerce-recharges';

import { computed, onBeforeUnmount, reactive, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { Alert, Button, Card, Empty, Select, Spin, Tag } from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  getCommerceProductApi,
  getCommerceProductsApi,
} from '#/api/commerce-products';
import { getRechargeBotsApi } from '#/api/commerce-recharges';
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import CdkCodeList from './cdk-code-list.vue';
import CdkIssueAction from './cdk-issue-action.vue';
import CdkRechargeManager from './cdk-recharge-manager.vue';
import { serviceBlocker } from './product-service-access';

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();
const canRead = computed(
  () =>
    route.name === 'CommerceCdks' &&
    auth.moduleEnabled('commerce') &&
    auth.can('commerce.orders.read'),
);
const canManage = computed(() => auth.can('commerce.orders'));
const canRecharge = computed(
  () => canManage.value && auth.moduleEnabled('recharge'),
);
const canProduct = computed(
  () => auth.can('commerce.products.manage') && auth.moduleEnabled('products'),
);
const bot = shallowRef<RechargeBot>();
const product = shallowRef<CommerceProduct>();
const productError = shallowRef('');
const loadingProduct = shallowRef(false);
const scope = shallowRef<'all' | CommerceCdkKind>('all');
const issuedRequestId = shallowRef<string>();
const kinds = [
  { label: '全部卡密', value: 'all' },
  { label: '商品码', value: 'product' },
  { label: '充值码', value: 'recharge' },
];
const bots = reactive(
  useEntityOptions({
    find: async (id) => {
      const { results } = await getRechargeBotsApi({ id });
      return results[0];
    },
    label: (item) => `${item.name} · #${item.id}`,
    list: getRechargeBotsApi,
  }),
);
const products = reactive(
  useEntityOptions<CommerceProduct>({
    label: (item) =>
      item.bot === bot.value?.id ? `${item.name} · #${item.id}` : undefined,
    list: (params) => {
      if (!bot.value || !canProduct.value) throw new Error('请先选择机器人');
      return getCommerceProductsApi({ ...params, bot: bot.value.id });
    },
  }),
);
const productBlocker = computed(() => {
  const item = product.value;
  if (!item) return '';
  if (!item.telegram_bot_id) return '请先绑定机器人身份。';
  if (item.subscription_days && !auth.moduleEnabled('subscriptions'))
    return '商品订阅模块已关闭。';
  if (!item.cdk_enabled) return '请在商品管理中开启该商品的商品码兑换。';
  return serviceBlocker(item);
});
const productHint = computed(() => {
  if (productBlocker.value) return productBlocker.value;
  if (product.value && !product.value.enabled)
    return '该商品已下架，重新上架后才可兑换。';
  if (!products.selected) return '选择商品后可生成商品码并筛选记录。';
  return '';
});

async function restoreBot() {
  bot.value = undefined;
  scope.value = 'all';
  issuedRequestId.value = undefined;
  products.reset();
  bots.reset();
  if (!canRead.value) return;
  // 只在没有指定机器人时默认选择第一台，错误链接不能切换到其他机器人。
  const selected = await bots.resolve(route.query.bot, true);
  if (selected && bots.selected?.value === selected.id) bot.value = selected;
}

function changeBot(option?: EntityOption) {
  if (!option) return;
  const id = String(option.value);
  if (id === route.query.bot) return restoreBot();
  return router.replace({
    path: route.path,
    query: { ...route.query, bot: id },
  });
}

function changeProduct(option?: EntityOption) {
  products.select(option);
  issuedRequestId.value = undefined;
  if (option) scope.value = 'product';
}

function changeScope(value: unknown) {
  if (value !== 'all' && value !== 'product' && value !== 'recharge') return;
  if (value !== 'product') products.select(undefined);
  scope.value = value;
  issuedRequestId.value = undefined;
}

function reviewBatch(kind: CommerceCdkKind, requestId?: string) {
  if (!requestId) return;
  changeScope(kind);
  issuedRequestId.value = requestId;
}

watch(
  [() => auth.session?.user?.id, () => route.query.bot, canRead],
  restoreBot,
  { immediate: true },
);
watch(canProduct, () => {
  products.reset();
  issuedRequestId.value = undefined;
});
watch(
  [bot, () => products.selected],
  async ([owner, selected], _, onCleanup) => {
    product.value = undefined;
    productError.value = '';
    loadingProduct.value = false;
    if (!owner || !selected || !canProduct.value) return;
    const controller = new AbortController();
    const { signal } = controller;
    onCleanup(() => controller.abort());
    loadingProduct.value = true;
    try {
      const item = await getCommerceProductApi(selected.value, signal);
      if (signal.aborted) return;
      if (
        item.id !== selected.value ||
        item.bot !== owner.id ||
        item.telegram_bot_id !== owner.telegram_bot_id
      ) {
        productError.value = '商品或机器人身份已变化，请重新选择机器人。';
        return;
      }
      product.value = item;
    } catch (error) {
      if (!signal.aborted)
        productError.value = botApiErrorMessage(
          error,
          '商品加载失败，请重新选择。',
        );
    } finally {
      if (!signal.aborted) loadingProduct.value = false;
    }
  },
);
onBeforeUnmount(() => {
  bots.reset();
  products.reset();
});
</script>

<template>
  <ManagementPage
    title="卡密管理"
    description="按机器人管理商品码和充值码。完整卡密只在生成时显示一次，历史记录仅显示尾号。"
  >
    <Alert
      v-if="!canRead"
      show-icon
      type="warning"
      message="当前无法查看商城卡密。"
    />
    <template v-else>
      <Card class="mb-5">
        <div class="management-toolbar">
          <div class="management-toolbar-actions">
            <h2 class="mr-2 text-base font-semibold">机器人</h2>
            <EntitySelect
              class="w-64 max-w-full"
              placeholder="选择机器人"
              :has-more="bots.hasMore"
              :loading="bots.listLoading || bots.selectionLoading"
              :options="bots.options"
              :value="bot?.id"
              @search="bots.search"
              @select="changeBot"
              @load-more="bots.loadMore"
            />
            <Tag v-if="!canManage && !canProduct">只读</Tag>
          </div>
          <CdkRechargeManager
            v-if="bot && canRecharge"
            controls-only
            :bot="bot.id"
            :telegram-bot-id="bot.telegram_bot_id"
            @reload="restoreBot"
            @closed="reviewBatch('recharge', $event)"
          />
        </div>
        <Alert
          v-if="bots.error"
          class="mt-3"
          type="warning"
          show-icon
          :message="
            bots.error === 'invalid'
              ? '链接指定的机器人不存在或 ID 无效，请重新选择。'
              : '机器人加载失败，请重试。'
          "
        >
          <template #action>
            <Button size="small" @click="restoreBot">重试</Button>
          </template>
        </Alert>
        <div
          v-else-if="bot && canProduct"
          class="management-toolbar-actions mt-4"
        >
          <h2 class="mr-2 text-base font-semibold">商品码</h2>
          <EntitySelect
            allow-clear
            class="w-64 max-w-full"
            placeholder="选择商品"
            :has-more="products.hasMore"
            :loading="products.listLoading || loadingProduct"
            :options="products.options"
            :value="products.selected?.value"
            @search="products.search"
            @select="changeProduct"
            @load-more="products.loadMore"
          />
          <CdkIssueAction
            v-if="product"
            :key="productBlocker"
            standalone
            :bot="bot.id"
            :telegram-bot-id="bot.telegram_bot_id"
            :product="product"
            :enabled="!productBlocker"
            :disabled="false"
            @closed="reviewBatch('product', $event)"
          />
          <Button v-else disabled type="primary" :loading="loadingProduct">
            生成商品码
          </Button>
          <template v-if="productError">
            <span class="text-destructive text-sm">{{ productError }}</span>
            <Button size="small" @click="restoreBot">重新选择机器人</Button>
          </template>
          <div v-else-if="productHint" class="text-muted-foreground text-sm">
            {{ productHint }}
          </div>
        </div>
      </Card>
      <Card v-if="bot" title="卡密记录">
        <CdkCodeList
          :bot="bot.id"
          :telegram-bot-id="bot.telegram_bot_id"
          :scope="scope"
          :product-id="products.selected?.value"
          :issued-request-id="issuedRequestId"
        >
          <template #filters>
            <Select
              aria-label="卡密类型"
              class="w-32"
              :value="scope"
              :options="kinds"
              @change="changeScope"
            />
          </template>
        </CdkCodeList>
      </Card>
      <Spin v-else-if="bots.selectionLoading" class="block py-8" />
      <Empty v-else-if="!bots.error" description="暂无可用机器人" />
    </template>
  </ManagementPage>
</template>
