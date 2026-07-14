/** @odoo-module **/

import { ListController } from "@web/views/list/list_controller";
import { registry } from '@web/core/registry';
import { listView } from '@web/views/list/list_view';
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";

export class LittleCabListController extends ListController {
    setup() {
        super.setup();
        this.orm = useService("orm");
        this.notification = useService("notification");
    }

    async onSyncDeliveriesClick() {
        try {
            await this.orm.call("little.cab.delivery.record", "action_refresh_little_deliveries", []);
            this.notification.add(_t("Little Cab deliveries synced successfully!"), {
                title: _t("Success"),
                type: "success",
            });
            await this.model.load();
        } catch (error) {
            console.error("Error syncing Little Cab deliveries:", error);
            this.notification.add(_t("Failed to sync Little Cab deliveries."), {
                title: _t("Error"),
                type: "danger",
                sticky: true,
            });
        }
    }
}

registry.category("views").add("little_cab_delivery_tree", {
    ...listView,
    Controller: LittleCabListController,
    buttonTemplate: "little_carrier.ListView.Buttons",
});
