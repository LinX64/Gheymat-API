import { WorkerEntrypoint } from "cloudflare:workers";
import { type AdminAction, cancelByEmail, changeCustomer, giveByEmail, listCustomers, twoStepOff } from "./admin";
import type { Env } from "./env";

export class AdminApi extends WorkerEntrypoint<Env> {
  list() {
    return listCustomers(this.env, Date.now());
  }

  change(id: string, action: AdminAction) {
    return changeCustomer(this.env, Date.now(), id, action);
  }

  giveByEmail(email: string, plan: string, until: number | null) {
    return giveByEmail(this.env, Date.now(), email, plan, until);
  }

  cancelByEmail(email: string) {
    return cancelByEmail(this.env, email);
  }

  twoStepOff(uid: string, email: string) {
    return twoStepOff(this.env, uid, email);
  }
}
