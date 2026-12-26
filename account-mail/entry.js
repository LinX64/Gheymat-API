import { WorkerEntrypoint } from "cloudflare:workers";
import { sendCode } from "./index.js";
import { confirmedUser, usersById } from "./users.js";

export { default, Quota } from "./index.js";

export class AccountCodes extends WorkerEntrypoint {
  send(email, code) {
    return sendCode(this.env, email, code);
  }
}

export class AdminUsers extends WorkerEntrypoint {
  byId(uids) {
    return usersById(this.env, uids);
  }

  confirmed(email) {
    return confirmedUser(this.env, email);
  }
}
