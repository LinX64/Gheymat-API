const LATIN = "Lexend,-apple-system,'Segoe UI',Roboto,Arial,sans-serif";
const PERSIAN = "Vazirmatn,-apple-system,'Segoe UI',Roboto,Tahoma,sans-serif";
const SITE = "https://gheymatapp.com";
const FONTS = `${SITE}/fonts/`;
const FACES = [
  ["Lexend", "lexend-latin", "U+0000-00FF,U+2000-206F"],
  ["Vazirmatn", "vazirmatn-latin", "U+0000-00FF"],
  ["Vazirmatn", "vazirmatn-arabic", "U+0600-06FF,U+200C-200F,U+FB50-FDFF,U+FE70-FEFC"],
]
  .map(([name, file, range]) => `@font-face{font-family:${name};font-weight:400 700;src:url(${FONTS}${file}.woff2) format('woff2');unicode-range:${range}}`)
  .join("");

const MAILS = {
  reset: {
    subject: "Reset your Gheymat AI password | تغییر رمز عبور قیمت",
    en: {
      title: "Set a new password",
      text: "We got a request to reset the password for your Gheymat AI account,",
      button: "Choose a new password",
      note: "Didn’t ask for this? Ignore this email. Your password stays the same.",
    },
    fa: {
      title: "انتخاب رمز عبور تازه",
      text: "درخواستی برای تغییر رمز عبور حساب قیمت شما رسیده است:",
      button: "انتخاب رمز عبور تازه",
      note: "اگر این درخواست از شما نبوده، این ایمیل را نادیده بگیرید. رمز عبور شما تغییر نمی‌کند.",
    },
  },
  verify: {
    subject: "Confirm your email for Gheymat AI | تأیید ایمیل قیمت",
    en: {
      title: "Confirm your email",
      text: "Tap the button to confirm the email address of your Gheymat AI account,",
      button: "Confirm email",
      note: "Didn’t create this account? Ignore this email.",
    },
    fa: {
      title: "تأیید ایمیل",
      text: "برای تأیید ایمیل حساب قیمت خود، دکمه را بزنید:",
      button: "تأیید ایمیل",
      note: "اگر شما این حساب را نساخته‌اید، این ایمیل را نادیده بگیرید.",
    },
  },
  code: {
    subject: "Your Gheymat AI dashboard code | کد داشبورد قیمت",
    en: {
      title: "Your dashboard code",
      text: "Enter this code within 10 minutes to turn on two-step sign-in for the website dashboard, signed in as",
      note: "Didn’t ask for this? Someone else may know your password: change your password now, and do not share this code.",
    },
    fa: {
      title: "کد داشبورد",
      text: "برای فعال کردن ورود دومرحله‌ای داشبورد وب‌سایت، این کد را تا ۱۰ دقیقه وارد کنید. درخواست با این حساب ثبت شده است:",
      note: "اگر این درخواست از شما نبوده، شاید کس دیگری رمز عبور شما را می‌داند: همین حالا رمز عبور را تغییر دهید و این کد را به کسی ندهید.",
    },
  },
};

export function escapeHtml(value) {
  return value.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

function section({ copy, rtl, email, link, code }) {
  const font = rtl ? PERSIAN : LATIN;
  const side = rtl ? "right" : "left";
  const end = rtl ? "" : ".";
  const action = code
    ? `<p dir="ltr" style="margin:0;padding:15px 24px;text-align:center;font-family:${LATIN};font-size:32px;line-height:40px;font-weight:600;letter-spacing:8px;color:#0A0A0B;background:#F2F2F7;border-radius:20px">${code}</p>`
    : `<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td align="center" bgcolor="#0A0A0B" style="border-radius:26px"><a href="${link}" style="display:block;padding:15px 24px;font-family:${font};font-size:16px;line-height:22px;font-weight:600;color:#FFFFFF;text-decoration:none;border-radius:26px">${copy.button}</a></td></tr></table>`;
  return `<tr><td dir="${rtl ? "rtl" : "ltr"}" align="${side}" style="padding:28px 28px 0;font-family:${font};text-align:${side}">
<p style="margin:0 0 8px;font-size:22px;line-height:30px;font-weight:600;color:#0A0A0B">${copy.title}</p>
<p style="margin:0 0 20px;font-size:16px;line-height:26px;color:#55555B">${copy.text} <span dir="ltr" style="color:#0A0A0B">${email}</span>${end}</p>
${action}
<p style="margin:16px 0 0;font-size:14px;line-height:22px;color:#6B6B70">${copy.note}</p>
</td></tr>`;
}

function actionLinks(kind, link) {
  const code = new URL(link).searchParams.get("oobCode");
  if (!code) throw new Error("link_without_code");
  const page = `account#${new URLSearchParams({ mode: kind, code })}`;
  return { en: `${SITE}/${page}`, fa: `${SITE}/fa/${page}` };
}

export function messageMail({ kind, topic, message, lang, appVersion, email, confirmed }) {
  const subject = [kind === "idea" ? "Idea from the iPhone app" : "Contact us", topic, appVersion].filter(Boolean).join(", ");
  const details = [["Kind", kind], ["Topic", topic ?? "none"], ["Language", lang], ["App version", appVersion], ["From", email], ["Address confirmed", confirmed ? "yes" : "no"]].map(([name, value]) => `${name}: ${value}`);
  const html = `<!DOCTYPE html><html><head><meta charset="utf-8"></head><body style="font-family:${LATIN};font-size:16px;line-height:26px">
<div dir="auto" style="white-space:pre-wrap">${escapeHtml(message)}</div>
<hr>
<p>${details.map(escapeHtml).join("<br>")}</p>
</body></html>`;
  const text = `${message}\n\n---\n\n${details.join("\n")}`;
  return { subject, html, text };
}

export function mail(kind, email, value) {
  const { subject, en, fa } = MAILS[kind];
  const links = kind === "code" ? {} : actionLinks(kind, value);
  const code = kind === "code" ? escapeHtml(value) : undefined;
  const safe = escapeHtml(email);
  const html = `<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>${FACES}</style></head><body style="margin:0;background:#F2F2F7">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#F2F2F7" style="background:#F2F2F7"><tr><td align="center" style="padding:28px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:480px">
<tr><td align="center" style="padding:0 0 20px"><img src="https://gheymatapp.com/img/icon-192.png" width="56" height="56" alt="Gheymat AI" style="display:block;border:0;border-radius:14px"></td></tr>
<tr><td><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#FFFFFF" style="background:#FFFFFF;border-radius:24px">
${section({ copy: en, rtl: false, email: safe, link: escapeHtml(links.en ?? ""), code })}
<tr><td style="padding:28px 28px 0"><div style="height:1px;line-height:1px;font-size:1px;background:#E5E5EA">&nbsp;</div></td></tr>
${section({ copy: fa, rtl: true, email: safe, link: escapeHtml(links.fa ?? ""), code })}
<tr><td style="padding:0 0 28px;font-size:1px;line-height:1px">&nbsp;</td></tr>
</table></td></tr>
<tr><td align="center" style="padding:20px 16px 0;font-family:${LATIN};font-size:14px;line-height:22px;color:#6B6B70">Gheymat AI<br><a href="mailto:support@gheymatapp.com" style="color:#6B6B70">support@gheymatapp.com</a></td></tr>
</table></td></tr></table></body></html>`;
  const text = [[en, links.en], [fa, links.fa]].map(([copy, url]) => `${copy.title}\n\n${copy.text} ${email}\n\n${url ? `${copy.button}: ${url}` : value}\n\n${copy.note}`).join("\n\n---\n\n");
  return { subject, html, text };
}
