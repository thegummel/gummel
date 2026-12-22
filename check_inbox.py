"""Read-only search for one generated request ID. Never downloads message bodies."""
import imaplib,os,re,ssl,sys
from server import MAIL

def check(number):
    if not re.fullmatch("UN-[0-9]{8}-[A-F0-9]{12}",number):
        raise SystemExit("Expected UN-YYYYMMDD-XXXXXXXXXXXX")
    with imaplib.IMAP4_SSL("imap.timeweb.ru",993,ssl_context=ssl.create_default_context(),timeout=15) as im:
        im.login(MAIL,os.getenv("IMAP_PASSWORD") or os.environ["SMTP_PASSWORD"])
        im.select("INBOX",readonly=True)
        status,ids=im.uid("SEARCH",None,"HEADER","Message-ID",f'"<{number}@uniumm.ru>"')
        if status!="OK" or not ids[0]:
            raise SystemExit("No matching Message-ID in INBOX. Check spam and queue manually.")
        print("INBOX",number,"UID",ids[0].decode())
if __name__=="__main__":
    check(sys.argv[1])
