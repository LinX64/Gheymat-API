import { WorkerEntrypoint } from "cloudflare:workers";
import { confirmedUser, usersById } from "./users.js";

export { default, Quota } from "./index.js";

export class AdminUsers extends WorkerEntrypoint {
  byId(uids) {
    return usersById(this.env, uids);
  }

  confirmed(email) {
    return confirmedUser(this.env, email);
  }
}
