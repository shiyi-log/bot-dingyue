<script setup lang="ts">
import type { EntityOption } from '../use-entity-options';

import type { CommerceProduct } from '#/api/commerce-products';

import { shallowRef, watch } from 'vue';

import { Button } from 'ant-design-vue';

import {
  getCommerceProductApi,
  getCommerceProductsApi,
} from '#/api/commerce-products';

import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';

const props = defineProps<{ botId: number; disabled: boolean }>();
const productId = defineModel<null | number>({ required: true });
const listFailed = shallowRef(false);
let revision = 0;

const products = useEntityOptions<CommerceProduct>({
  find: getCommerceProductApi,
  label(item) {
    if (
      item.bot !== props.botId ||
      item.service !== null ||
      !(item.subscription_days > 0)
    )
      return;
    return `${item.name} · #${item.id} · ${item.price} ${item.currency} / ${item.subscription_days} 天${item.enabled ? '' : '（已下架）'}`;
  },
  async list(params) {
    const current = ++revision;
    listFailed.value = false;
    try {
      const data = await getCommerceProductsApi({
        ...params,
        bot: props.botId,
        enabled: true,
        kind: 'subscription',
      });
      // 已绑定的下架套餐仍可显示，但不能作为新绑定项。
      return { ...data, results: data.results.filter((item) => item.enabled) };
    } catch (error) {
      if (current === revision) listFailed.value = true;
      throw error;
    }
  },
});
const { error, hasMore, listLoading, options, selected, selectionLoading } =
  products;

function select(option: EntityOption | undefined) {
  if (props.disabled || selectionLoading.value) return;
  products.select(option);
  productId.value = option?.value ?? null;
}

function restore() {
  revision++;
  products.reset();
  listFailed.value = false;
  if (productId.value) void products.resolve(String(productId.value));
}

watch(() => props.botId, restore, { immediate: true });
watch(productId, (id) => {
  if (id !== (selected.value?.value ?? null)) restore();
});
</script>

<template>
  <div>
    <EntitySelect
      class="w-full"
      :value="selected?.value"
      :options="options"
      :has-more="hasMore"
      :loading="selectionLoading || listLoading"
      :disabled="disabled || selectionLoading"
      allow-clear
      placeholder="选择付费订阅商品"
      @load-more="products.loadMore"
      @search="products.search"
      @select="select"
    />
    <div v-if="error && productId" class="text-sm text-amber-700" role="alert">
      无法核对已绑定的商品 #{{ productId }}。不修改该项会保留原绑定。
      <Button :disabled="disabled" size="small" type="link" @click="restore">
        重试
      </Button>
      <Button
        :disabled="disabled"
        size="small"
        type="link"
        @click="select(undefined)"
      >
        解除绑定
      </Button>
    </div>
    <div v-if="listFailed" class="text-sm text-destructive" role="alert">
      商品加载失败，请重新搜索或重试加载更多。
    </div>
  </div>
</template>
