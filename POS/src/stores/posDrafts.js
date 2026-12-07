import {
	deleteDraft,
	getDraftsCount,
	saveDraft,
	getAllDrafts,
	updateDraft,
} from "@/utils/draftManager";
import { useToast } from "@/composables/useToast";
import { defineStore } from "pinia";
import { ref } from "vue";
import { call } from "@/utils/apiWrapper";
import { getLocalDateOffsetString, getLocalDateString, parseFrappeDateTime } from "@/utils/date";
import { parseError } from "@/utils/errorHandler";
import { isOffline } from "@/utils/offline";
import { usePOSShiftStore } from "./posShift";
import { usePOSSettingsStore } from "./posSettings";
import { session } from "@/data/session";

export function isProcessedDraft(draft) {
	if (!draft) return false;
	if (draft.doctype === "Quotation") {
		return Boolean(
			draft.status === "Ordered" ||
			draft.status === "Expired" ||
			draft.status === "Lost" ||
			draft.status === "Cancelled" ||
			draft.linked_invoice
		);
	}
	return (
		draft.status === "Billed" ||
		draft.status === "Completed" ||
		draft.status === "Closed" ||
		draft.status === "Cancelled"
	);
}

export const usePOSDraftsStore = defineStore("posDrafts", () => {
	// Use custom toast
	const { showSuccess, showError, showWarning } = useToast();
	const shiftStore = usePOSShiftStore();
	const settingsStore = usePOSSettingsStore();

	// State
	const draftsCount = ref(0);
	const drafts = ref([]);

	// Actions
	async function updateDraftsCount() {
		try {
			if (!isOffline()) {
				await loadDrafts();
			} else {
				draftsCount.value = await getDraftsCount();
			}
		} catch (error) {
			console.error("Error getting drafts count:", error);
		}
	}

	async function loadDrafts() {
		try {
			if (!isOffline()) {
				const shiftName = shiftStore.currentShift?.name || "";
				const [serverDrafts, serverQuotations] = await Promise.all([
					call("pos_next.api.invoices.get_draft_invoices", {
						pos_opening_shift: shiftName,
						doctype: "Sales Order",
					}),
					call("pos_next.api.invoices.get_draft_invoices", {
						pos_opening_shift: shiftName,
						doctype: "Quotation",
					}),
				]);

				const mappedDrafts = (serverDrafts || []).map((draft) => ({
					draft_id: draft.name,
					doctype: "Sales Order",
					docstatus: draft.docstatus,
					status: draft.status,
					owner: draft.owner,
					owner_full_name: draft.owner_full_name || null,
					customer: draft.customer
						? { name: draft.customer, customer_name: draft.customer_name || draft.customer }
						: null,
					customer_name: draft.customer_name || draft.customer || "",
					transaction_date: draft.transaction_date || null,
					created_at: draft.creation || draft.modified || draft.transaction_date,
					grand_total: Number(draft.grand_total || 0),
					discount_amount: Number(draft.discount_amount || 0),
					items: (draft.items || []).map((item) => {
						const q = Number(item.qty ?? item.quantity ?? 0);
						const r = Number(item.rate ?? 0);
						return {
							item_code: item.item_code,
							item_name: item.item_name,
							rate: r,
							price_list_rate: item.price_list_rate,
							discount_percentage: Number(item.discount_percentage ?? 0),
							discount_amount: Number(item.discount_amount ?? 0),
							qty: q,
							quantity: q,
							amount: Number(item.amount ?? q * r),
							uom: item.uom,
							stock_uom: item.stock_uom || item.uom,
							conversion_factor: Number(item.conversion_factor || 1) || 1,
							warehouse: item.warehouse || "",
							custom_medida: item.custom_medida || "",
							is_stock_item: item.is_stock_item ?? 1,
							custom_allow_pos_rate_edit: item.custom_allow_pos_rate_edit ? 1 : 0,
							is_rate_manually_edited: item.is_rate_manually_edited ? 1 : 0,
							original_rate: item.original_rate ?? null,
							image: item.image,
							so_detail: item.name, // Link to Sales Order Item child row ID
						};
					}),
					applied_offers: draft.applied_offers || [],
				}));

				const mappedQuotations = (serverQuotations || []).map((draft) => ({
					draft_id: draft.name,
					doctype: "Quotation",
					docstatus: draft.docstatus,
					status: draft.status,
					owner: draft.owner,
					owner_full_name: draft.owner_full_name || null,
					linked_invoice: draft.linked_invoice || null,
					linked_sales_order: draft.linked_sales_order || null,
					customer: draft.party_name
						? { name: draft.party_name, customer_name: draft.customer_name || draft.party_name }
						: null,
					customer_name: draft.customer_name || draft.party_name || "",
					transaction_date: draft.transaction_date || null,
					created_at: draft.creation || draft.modified || draft.transaction_date,
					valid_till: draft.valid_till || null,
					grand_total: Number(draft.grand_total || 0),
					discount_amount: Number(draft.discount_amount || 0),
					items: (draft.items || []).map((item) => {
						const q = Number(item.qty ?? item.quantity ?? 0);
						const r = Number(item.rate ?? 0);
						return {
							item_code: item.item_code,
							item_name: item.item_name,
							rate: r,
							price_list_rate: item.price_list_rate,
							discount_percentage: Number(item.discount_percentage ?? 0),
							discount_amount: Number(item.discount_amount ?? 0),
							qty: q,
							quantity: q,
							amount: Number(item.amount ?? q * r),
							uom: item.uom,
							stock_uom: item.stock_uom || item.uom,
							conversion_factor: Number(item.conversion_factor || 1) || 1,
							warehouse: item.warehouse || "",
							custom_medida: item.custom_medida || "",
							is_stock_item: item.is_stock_item ?? 1,
							custom_allow_pos_rate_edit: item.custom_allow_pos_rate_edit ? 1 : 0,
							is_rate_manually_edited: item.is_rate_manually_edited ? 1 : 0,
							original_rate: item.original_rate ?? null,
							image: item.image,
							so_detail: item.name, // Will be mapped to quotation_item during checkout
						};
					}),
					applied_offers: draft.applied_offers || [],
				}));

				const allDrafts = [...mappedDrafts, ...mappedQuotations];
				allDrafts.sort((a, b) => {
					const dateA = parseFrappeDateTime(a.created_at)?.getTime() || 0;
					const dateB = parseFrappeDateTime(b.created_at)?.getTime() || 0;
					return dateB - dateA;
				});
				drafts.value = allDrafts;
				draftsCount.value = drafts.value.filter((d) => !isProcessedDraft(d)).length;
				return;
			}

			// Fallback to local
			drafts.value = await getAllDrafts();
			draftsCount.value = drafts.value.filter((d) => !isProcessedDraft(d)).length;
		} catch (error) {
			console.error("Error loading drafts:", error);
			// Fallback to local
			drafts.value = await getAllDrafts();
			draftsCount.value = drafts.value.filter((d) => !isProcessedDraft(d)).length;
		}
	}

	async function saveDraftInvoice(
		invoiceItems,
		customer,
		posProfile,
		appliedOffers = [],
		draftId = null,
		doctype = "Sales Order",
		submit = false,
		additionalDiscount = 0
	) {
		if (invoiceItems.length === 0) {
			showWarning(__("Cannot save an empty cart as draft"));
			return null;
		}

		if (!customer) {
			showWarning(__("Please select a customer before saving a pre-sale"));
			return null;
		}

		const zeroRateService = invoiceItems.find(
			(it) => !it.is_free_item && Boolean(it.custom_allow_pos_rate_edit) && Number(it.rate || 0) <= 0
		);
		if (zeroRateService) {
			showWarning(
				__('Ingresa un precio mayor a 0 para "{0}" antes de guardar.', [
					zeroRateService.item_name || zeroRateService.item_code,
				])
			);
			return null;
		}

		try {
			if (!isOffline()) {
				const today = getLocalDateString();
				const isUpdatingServerDoc = Boolean(draftId && !draftId.startsWith("DRAFT-"));
				const formattedItems = invoiceItems.map(item => ({
					so_detail: item.so_detail || null,
					item_code: item.item_code,
					item_name: item.item_name,
					qty: item.quantity,
					rate: item.rate,
					price_list_rate: item.price_list_rate,
					is_rate_manually_edited: item.is_rate_manually_edited ? 1 : 0,
					original_rate: item.original_rate ?? null,
					discount_percentage: Number(item.discount_percentage || 0),
					discount_amount: Number(item.discount_amount || 0),
					uom: item.uom,
					conversion_factor: Number(item.conversion_factor || 1) || 1,
					warehouse: item.warehouse || shiftStore.profileWarehouse || "",
					custom_medida: item.custom_medida || "",
					delivery_date: today, // Required for Sales Order Item
				}));

				const invoiceData = {
					doctype: doctype,
					docstatus: submit ? 1 : 0,
					pos_profile: posProfile,
					posa_pos_opening_shift: shiftStore.currentShift?.name,
					customer: customer?.name || customer,
					items: formattedItems,
				};

				const extraDiscount = Number(additionalDiscount || 0);
				if (extraDiscount > 0 || isUpdatingServerDoc) {
					invoiceData.discount_amount = extraDiscount > 0 ? extraDiscount : 0;
				}

				if (doctype === "Sales Order") {
					invoiceData.delivery_date = today;
					invoiceData.transaction_date = today;
					invoiceData.items = formattedItems.map(item => ({
						...item,
						delivery_date: today
					}));
				} else if (doctype === "Quotation") {
					invoiceData.transaction_date = today;
					const validityDays = settingsStore.quotationValidityDays || 3;
					invoiceData.valid_till = getLocalDateOffsetString(validityDays);
				}

				// If we are updating an existing server document
				if (isUpdatingServerDoc) {
					invoiceData.name = draftId;
				}

				const result = await call("pos_next.api.invoices.update_invoice", {
					data: invoiceData
				});

				const serverDoc = result?.data || result;
				if (!serverDoc || !serverDoc.name) {
					throw new Error("Invalid server draft response");
				}

				const serverItems = Array.isArray(serverDoc.items) ? serverDoc.items : [];
				const normalizedItems = invoiceItems.map((item, idx) => {
					const q = Number(item.quantity ?? item.qty ?? 1) || 1;
					const r = Number(item.rate ?? item.price ?? 0) || 0;
					const matchedServerItem = serverItems[idx];
					return {
						...item,
						so_detail: matchedServerItem?.name || item.so_detail || null,
						qty: q,
						quantity: q,
						rate: r,
						amount: Number(item.amount ?? q * r) || q * r,
					};
				});
				const computedTotal = normalizedItems.reduce((sum, it) => sum + (Number(it.amount) || 0), 0);
				const computedUnits = normalizedItems.reduce((sum, it) => sum + (Number(it.quantity) || 0), 0);

				const savedDraft = {
					draft_id: serverDoc.name,
					doctype: serverDoc.doctype || doctype,
					docstatus: serverDoc.docstatus ?? (submit ? 1 : 0),
					was_updated: isUpdatingServerDoc,
					owner: serverDoc.owner || session.user,
					customer: customer || serverDoc.customer || serverDoc.party_name,
					customer_name:
						customer?.customer_name ||
						serverDoc.customer_name ||
						(typeof customer === "string" ? customer : "") ||
						serverDoc.party_name ||
						"",
					created_at: serverDoc.transaction_date || serverDoc.creation || today,
					valid_till: serverDoc.valid_till || invoiceData.valid_till || null,
					grand_total: Number(serverDoc.grand_total ?? serverDoc.rounded_total ?? computedTotal) || computedTotal,
					total_qty: Number(serverDoc.total_qty ?? computedUnits) || computedUnits,
					items: normalizedItems,
					applied_offers: appliedOffers,
				};

				await loadDrafts();
				showSuccess(
					doctype === "Quotation"
						? (isUpdatingServerDoc
							? __("Cotización actualizada exitosamente")
							: __("Cotización registrada exitosamente"))
						: (isUpdatingServerDoc
							? __("Pre-venta actualizada exitosamente")
							: __("Pre-venta registrada exitosamente"))
				);
				return savedDraft;
			} else {
				const normalizedOfflineItems = invoiceItems.map((item) => {
					const q = Number(item.quantity ?? item.qty ?? 1) || 1;
					const r = Number(item.rate ?? item.price ?? 0) || 0;
					return {
						...item,
						qty: q,
						quantity: q,
						rate: r,
						amount: Number(item.amount ?? q * r) || q * r,
					};
				});
				const offlineTotal = normalizedOfflineItems.reduce((sum, it) => sum + (Number(it.amount) || 0), 0);
				const offlineUnits = normalizedOfflineItems.reduce((sum, it) => sum + (Number(it.quantity) || 0), 0);

				const draftData = {
					doctype: doctype,
					pos_profile: posProfile,
					customer: customer,
					customer_name: customer?.customer_name || (typeof customer === "string" ? customer : ""),
					grand_total: offlineTotal,
					total_qty: offlineUnits,
					items: normalizedOfflineItems,
					applied_offers: appliedOffers,
					owner: session.user,
				};

				let savedDraft;
				if (draftId && draftId.startsWith("DRAFT-")) {
					savedDraft = await updateDraft(draftId, draftData);
				} else {
					savedDraft = await saveDraft(draftData);
				}

				await loadDrafts();
				showSuccess(__("Invoice saved as draft successfully"));
				return savedDraft;
			}
		} catch (error) {
			console.error("Error saving draft:", error);
			const parsed = parseError(error);
			showError(parsed.message || __("No se pudo guardar el documento"), parsed.title || null);
			return null;
		}
	}

	async function loadDraft(draft) {
		try {
			showSuccess(__("Draft invoice loaded successfully"));
			const profileWh = shiftStore.profileWarehouse || shiftStore.currentProfile?.warehouse || "";

			return {
				items: (draft.items || []).map(item => {
					const q = Number(item.qty ?? item.quantity ?? 1) || 1;
					const resolvedWh = item.warehouse || profileWh || "";
					return {
						...item,
						qty: q,
						quantity: q,
						discount_percentage: Number(item.discount_percentage ?? 0),
						discount_amount: Number(item.discount_amount ?? 0),
						conversion_factor: Number(item.conversion_factor || 1) || 1,
						warehouse: resolvedWh,
						is_stock_item: item.is_stock_item ?? 1,
						custom_allow_pos_rate_edit: item.custom_allow_pos_rate_edit ? 1 : 0,
						is_rate_manually_edited: item.is_rate_manually_edited ? 1 : 0,
						original_rate: item.original_rate ?? null,
						is_external_warehouse: Boolean(profileWh && resolvedWh && resolvedWh !== profileWh),
						so_detail: item.so_detail,
					};
				}),
				customer: draft.customer,
				discount_amount: Number(draft.discount_amount || 0),
				applied_offers: draft.applied_offers || [],
			};
		} catch (error) {
			console.error("Error loading draft:", error);
			showError(__("Failed to load draft"));
			throw error;
		}
	}

	async function deleteDraftById(draftId) {
		try {
			if (!isOffline() && !draftId.startsWith("DRAFT-")) {
				await call("pos_next.api.invoices.delete_invoice", {
					invoice: draftId,
					pos_profile: shiftStore.profileName || "",
				});
			} else {
				await deleteDraft(draftId);
			}
			await loadDrafts();
			showSuccess(__("Documento descartado correctamente"));
			return true;
		} catch (error) {
			console.error("Error deleting draft:", error);
			showError(error?.message || __("No se pudo descartar el documento"));
			return false;
		}
	}

	return {
		// State
		draftsCount,
		drafts,

		// Actions
		updateDraftsCount,
		loadDrafts,
		saveDraftInvoice,
		loadDraft,
		deleteDraft: deleteDraftById,
	};
});
