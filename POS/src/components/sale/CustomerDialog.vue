<template>
	<MdxModal v-model="show" :title="__('Directorio de Clientes')" size="lg">
		<div class="flex flex-col gap-3.5">
			<!-- Search Input -->
			<div class="relative">
				<!-- Search Icon -->
				<div
					class="absolute inset-y-0 start-0 ps-3 flex items-center pointer-events-none"
				>
					<svg
						class="h-4 w-4 text-slate-400"
						fill="none"
						stroke="currentColor"
						viewBox="0 0 24 24"
					>
						<path
							stroke-linecap="round"
							stroke-linejoin="round"
							stroke-width="2"
							d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"
						/>
					</svg>
				</div>
				<!-- Search Input -->
				<input
					id="customer-search"
					name="customer-search"
					:value="searchTerm"
					@input="handleSearchInput"
					type="text"
					:placeholder="__('Search customers by name, NIT/CI, mobile, or email...')"
					class="w-full h-10 border border-slate-200 rounded-xl ps-9 pe-8 text-sm text-slate-900 bg-white focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
					@keydown="handleKeydown"
					autofocus
					autocomplete="off"
					:aria-label="__('Search customers')"
				/>
				<!-- Clear Button -->
				<button
					v-if="searchTerm"
					type="button"
					@click="customerStore.clearSearch()"
					class="absolute inset-y-0 end-0 pe-3 flex items-center text-slate-400 hover:text-slate-600"
				>
					<svg class="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
						<path
							stroke-linecap="round"
							stroke-linejoin="round"
							stroke-width="2"
							d="M6 18L18 6M6 6l12 12"
						/>
					</svg>
				</button>
			</div>

			<p
				v-if="!loading && allCustomers.length > 0"
				class="text-start text-xs text-slate-500 flex items-center justify-between gap-2"
			>
				<span v-if="!searchTerm">{{
					__("Selecciona un cliente para la venta o edita sus datos ({0})", [allCustomers.length])
				}}</span>
				<span v-else>{{
					__("{0} of {1} customers", [customers.length, allCustomers.length])
				}}</span>
				<span v-if="customers.length > 0" class="hidden sm:inline text-slate-400">{{
					__("Use ↑↓ to navigate, Enter to select")
				}}</span>
			</p>

			<!-- Smart Recommendations -->
			<div v-if="recommendations.length > 0" class="flex flex-wrap gap-2 -mt-1">
				<div
					v-for="rec in recommendations"
					:key="rec.type"
					class="inline-flex items-center gap-1.5 px-2.5 py-1 bg-slate-100 text-slate-700 rounded-lg text-xs font-medium"
				>
					<span>{{ rec.text }}</span>
				</div>
			</div>

			<!-- Customers List - Optimized rendering -->
			<div class="max-h-[52vh] overflow-y-auto" style="will-change: scroll-position">
				<div v-if="loading" class="py-8 flex justify-center">
					<MdxLoadingSpinner size="md" :text="__('Loading customers...')" />
				</div>

				<div
					v-else-if="allCustomers.length === 0 && !loading"
					class="text-center py-8"
				>
					<svg
						class="mx-auto h-10 w-10 text-slate-300"
						fill="none"
						stroke="currentColor"
						viewBox="0 0 24 24"
					>
						<path
							stroke-linecap="round"
							stroke-linejoin="round"
							stroke-width="2"
							d="M12 4.354a4 4 0 110 5.292M15 21H3v-1a6 6 0 0112 0v1zm0 0h6v-1a6 6 0 00-9-5.197M13 7a4 4 0 11-8 0 4 4 0 018 0z"
						/>
					</svg>
					<p class="mt-2 text-sm font-semibold text-slate-600">
						{{ __("No customers available") }}
					</p>
					<p class="text-xs text-slate-400 mt-1">
						{{ __("Create your first customer to get started") }}
					</p>
				</div>

				<div
					v-else-if="customers.length === 0 && searchTerm.trim().length > 0"
					class="text-center py-8"
				>
					<svg
						class="mx-auto h-10 w-10 text-slate-300"
						fill="none"
						stroke="currentColor"
						viewBox="0 0 24 24"
					>
						<path
							stroke-linecap="round"
							stroke-linejoin="round"
							stroke-width="2"
							d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"
						/>
					</svg>
					<p class="mt-2 text-sm font-semibold text-slate-700">
						{{ __('No results for "{0}"', [searchTerm]) }}
					</p>
					<p class="text-xs text-slate-400 mt-1">
						{{ __("Try a different search term or create a new customer") }}
					</p>
				</div>

				<!-- Customer directory rows -->
				<div v-else class="flex flex-col gap-1.5">
					<div
						v-for="(customer, index) in customers"
						:key="customer.name"
						:class="[
							'w-full p-2.5 sm:p-3 rounded-xl border transition-all duration-75 flex items-center justify-between gap-2',
							index === selectedIndex
								? 'border-blue-600 bg-blue-50/50 shadow-sm'
								: 'border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50',
						]"
					>
						<button
							type="button"
							@click="selectCustomer(customer)"
							class="flex-1 min-w-0 text-start cursor-pointer"
						>
							<div class="flex items-center gap-2 min-w-0">
								<span class="font-bold text-sm text-slate-900 truncate">
									{{ customer.customer_name }}
								</span>
								<span
									v-if="customerStore.isDefaultWalkInCustomer(customer)"
									class="px-1.5 py-0.5 text-[10px] font-semibold bg-slate-100 text-slate-600 rounded flex-shrink-0"
								>
									{{ __("Por defecto") }}
								</span>
							</div>
							<div
								v-if="customer.custom_razon_social && customer.custom_razon_social !== customer.customer_name"
								class="text-[11px] font-medium text-slate-500 truncate mt-0.5"
							>
								{{ __("Razón Social") }}: {{ customer.custom_razon_social }}
							</div>
							<div class="flex flex-wrap items-center text-xs text-slate-600 mt-1 gap-x-4 gap-y-1">
								<span
									v-if="customer.tax_id"
									class="inline-flex items-center gap-1 tabular-nums text-slate-700 font-medium"
								>
									<svg class="w-3.5 h-3.5 text-slate-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
										<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 6H5a2 2 0 00-2 2v9a2 2 0 002 2h14a2 2 0 002-2V8a2 2 0 00-2-2h-5m-4 0V5a2 2 0 114 0v1m-4 0a2 2 0 104 0" />
									</svg>
									{{ __("NIT / CI") }}: {{ customer.tax_id }}
								</span>
								<span
									v-if="customer.mobile_no"
									class="inline-flex items-center gap-1 tabular-nums"
								>
									<svg class="w-3.5 h-3.5 text-slate-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
										<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M3 5a2 2 0 012-2h3.28a1 1 0 01.948.684l1.498 4.493a1 1 0 01-.502 1.21l-2.257 1.13a11.042 11.042 0 005.516 5.516l1.13-2.257a1 1 0 011.21-.502l4.493 1.498a1 1 0 01.684.949V19a2 2 0 01-2 2h-1C9.716 21 3 14.284 3 6V5z" />
									</svg>
									{{ customer.mobile_no }}
								</span>
								<span
									v-if="customer.email_id"
									class="inline-flex items-center gap-1"
								>
									<svg class="w-3.5 h-3.5 text-slate-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
										<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M3 8l7.89 5.26a2 2 0 002.22 0L21 8M5 19h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z" />
									</svg>
									{{ customer.email_id }}
								</span>
							</div>
						</button>
						<div class="flex items-center gap-1.5 flex-shrink-0">
							<button
								v-if="!customerStore.isDefaultWalkInCustomer(customer)"
								type="button"
								@click.stop="openEditCustomer(customer)"
								class="px-2.5 h-8 inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 active:bg-slate-100 text-xs font-semibold transition-colors touch-manipulation"
								:title="__('Editar cliente')"
								:aria-label="__('Editar cliente')"
							>
								<svg class="w-3.5 h-3.5 text-slate-500" fill="none" stroke="currentColor" viewBox="0 0 24 24" stroke-width="2">
									<path stroke-linecap="round" stroke-linejoin="round" d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
								</svg>
								<span class="hidden sm:inline">{{ __("Editar") }}</span>
							</button>
							<div v-if="index === selectedIndex" class="flex-shrink-0">
								<svg
									class="h-5 w-5 text-blue-600"
									fill="currentColor"
									viewBox="0 0 20 20"
								>
									<path
										fill-rule="evenodd"
										d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z"
										clip-rule="evenodd"
									/>
								</svg>
							</div>
						</div>
					</div>
				</div>
			</div>
		</div>

		<template #footer>
			<div class="flex items-center justify-between gap-2 w-full">
				<MdxButton variant="secondary" @click="createNewCustomer">
					{{ __("+ Create New Customer") }}
				</MdxButton>
				<MdxButton variant="ghost" @click="show = false">
					{{ __("Cancel") }}
				</MdxButton>
			</div>
		</template>
	</MdxModal>

	<!-- Create / Edit Customer Dialog -->
	<CreateCustomerDialog
		v-model="showCreateDialog"
		:pos-profile="posProfile"
		:customer="editingCustomer"
		@customer-created="handleCustomerCreated"
		@customer-updated="handleCustomerUpdated"
	/>
</template>

<script setup>
import { useCustomerSearchStore } from "@/stores/customerSearch";
import { MdxButton, MdxLoadingSpinner, MdxModal } from "mdx_ui";
import { storeToRefs } from "pinia";
import { computed, nextTick, onMounted, ref, watch } from "vue";
import CreateCustomerDialog from "./CreateCustomerDialog.vue";

const props = defineProps({
	modelValue: Boolean,
	posProfile: String,
});

const emit = defineEmits(["update:modelValue", "customer-selected", "customer-updated"]);

// Use Pinia store
const customerStore = useCustomerSearchStore();
const { filteredCustomers, loading, selectedIndex, searchTerm, allCustomers, recommendations } =
	storeToRefs(customerStore);

// Local state
const showCreateDialog = ref(false);
const editingCustomer = ref(null);
const reopenAfterChildClose = ref(false);

const show = computed({
	get: () => props.modelValue,
	set: (val) => emit("update:modelValue", val),
});

// Alias for template compatibility
const customers = computed(() => filteredCustomers.value);

// Load customers when dialog opens
watch(show, (newVal) => {
	if (newVal) {
		customerStore.clearSearch();
		// loadAllCustomers will skip if already loaded (unless forceReload=true)
		customerStore.loadAllCustomers(props.posProfile);
	}
});

// When child create/edit dialog closes, clear edit target and reopen directory if editing
watch(showCreateDialog, async (isOpen) => {
	if (!isOpen) {
		editingCustomer.value = null;
		if (reopenAfterChildClose.value) {
			reopenAfterChildClose.value = false;
			await nextTick();
			show.value = true;
		}
	}
});

// Handle search input with instant reactivity
function handleSearchInput(event) {
	const value = event.target.value;
	customerStore.setSearchTerm(value);
}

// Keyboard navigation
function handleKeydown(event) {
	if (customers.value.length === 0) return;

	if (event.key === "ArrowDown") {
		event.preventDefault();
		customerStore.setSelectedIndex(
			Math.min(selectedIndex.value + 1, customers.value.length - 1)
		);
	} else if (event.key === "ArrowUp") {
		event.preventDefault();
		customerStore.setSelectedIndex(Math.max(selectedIndex.value - 1, -1));
	} else if (event.key === "Enter") {
		event.preventDefault();
		if (selectedIndex.value >= 0 && selectedIndex.value < customers.value.length) {
			selectCustomer(customers.value[selectedIndex.value]);
		} else if (customers.value.length === 1) {
			selectCustomer(customers.value[0]);
		}
	} else if (event.key === "Escape") {
		show.value = false;
	}
}

onMounted(() => {
	if (props.posProfile) {
		customerStore.loadAllCustomers(props.posProfile);
		customerStore.loadCustomerHistory();
	}
});

function selectCustomer(customer) {
	// Track selection for recommendations
	customerStore.trackCustomerSelection(customer.name);

	emit("customer-selected", customer);
	show.value = false;
}

async function createNewCustomer() {
	editingCustomer.value = null;
	reopenAfterChildClose.value = false;
	show.value = false;
	await nextTick();
	showCreateDialog.value = true;
}

async function openEditCustomer(customer) {
	if (!customer || customerStore.isDefaultWalkInCustomer(customer)) return;
	editingCustomer.value = { ...customer };
	reopenAfterChildClose.value = true;
	show.value = false;
	await nextTick();
	showCreateDialog.value = true;
}

async function handleCustomerCreated(customer) {
	if (props.posProfile) {
		await customerStore.addCustomerToCache(customer);
	}

	// Track new customer selection
	customerStore.trackCustomerSelection(customer.name);

	emit("customer-selected", customer);
	show.value = false;
}

async function handleCustomerUpdated(updatedCustomer) {
	if (updatedCustomer?.name && props.posProfile) {
		await customerStore.addCustomerToCache(updatedCustomer);
	}
	if (updatedCustomer?.name) {
		emit("customer-updated", updatedCustomer);
	}
}
</script>

<style scoped>
.sr-only {
	position: absolute;
	width: 1px;
	height: 1px;
	padding: 0;
	margin: -1px;
	overflow: hidden;
	clip: rect(0, 0, 0, 0);
	white-space: nowrap;
	border-width: 0;
}
</style>
