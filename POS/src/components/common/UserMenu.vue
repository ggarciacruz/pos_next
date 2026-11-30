<template>
	<MdxUserMenu
		:userName="userName"
		:userRole="profileName || ''"
		:profileImage="profileImage || ''"
		:logoutLabel="__('Sign Out')"
		@logout="$emit('logout')"
		@menu-opened="$emit('menu-opened')"
		@menu-closed="$emit('menu-closed')"
	>
		<template #menu-items="{ close }">
			<div class="py-1" @click="close()">
				<slot name="menu-items"></slot>
			</div>
			<hr v-if="showDivider" class="my-1 border-slate-100" />
			<div @click="close()">
				<slot name="additional-actions"></slot>
			</div>
		</template>
	</MdxUserMenu>
</template>

<script setup>
import { MdxUserMenu } from "mdx_ui";

defineProps({
	userName: {
		type: String,
		required: true,
	},
	profileName: {
		type: String,
		default: null,
	},
	profileImage: {
		type: String,
		default: null,
	},
	showLogout: {
		type: Boolean,
		default: true,
	},
	showDivider: {
		type: Boolean,
		default: true,
	},
});

defineEmits(["logout", "menu-opened", "menu-closed"]);
</script>
