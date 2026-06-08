import os
import base64
import re
import logging
from datetime import datetime
from bs4 import BeautifulSoup
from tabulate import tabulate

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']

def get_gmail_service():
    creds = None
    if os.path.exists('token.json'):
        creds = Credentials.from_authorized_user_file('token.json', SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file('credentials.json', SCOPES)
            creds = flow.run_local_server(port=0)
        with open('token.json', 'w') as token:
            token.write(creds.to_json())
    return build('gmail', 'v1', credentials=creds)

def extract_body(payload):
    body_data = ""
    if 'parts' in payload:
        for part in payload['parts']:
            if part['mimeType'] == 'text/html':
                body_data = part['body'].get('data', '')
                break
            elif part['mimeType'] == 'text/plain' and not body_data:
                body_data = part['body'].get('data', '')
            elif 'parts' in part:
                body_data = extract_body(part)
    elif 'body' in payload and 'data' in payload['body']:
        body_data = payload['body']['data']
        
    if body_data:
        return base64.urlsafe_b64decode(body_data).decode('utf-8', errors='ignore')
    return ""

def main():
    logging.basicConfig(
        filename='aliexpress_parser.log', 
        filemode='w', 
        format='%(asctime)s - %(levelname)s - %(message)s', 
        level=logging.DEBUG
    )
    
    logging.info("--- Starting AliExpress Parsing Run ---")
    print("Initializing parser and setting up logs (check aliexpress_parser.log for details)...")
    
    service = get_gmail_service()
    print("Successfully authenticated. Fetching AliExpress emails from the last 30 days...")

    query = "from:AliExpress newer_than:30d"
    results = service.users().messages().list(userId='me', q=query, maxResults=100).execute()
    messages = results.get('messages', [])

    if not messages:
        print("No AliExpress emails found in the last 30 days.")
        logging.info("No messages found matching the query.")
        return

    consolidated_items = {}
    print(f"Found {len(messages)} messages. Processing in descending order (newest first)...")
    logging.info(f"Found {len(messages)} messages to process.")

    for msg in messages:
        msg_data = service.users().messages().get(userId='me', id=msg['id'], format='full').execute()
        
        internal_date = int(msg_data['internalDate']) / 1000.0
        email_date = datetime.fromtimestamp(internal_date).strftime('%d/%m/%Y %H:%M')
        
        headers = msg_data['payload'].get('headers', [])
        subject = next((header['value'] for header in headers if header['name'].lower() == 'subject'), "No Subject")
        subject_lower = subject.lower()
        
        logging.debug(f"Parsing Email [{email_date}] Subject: {subject}")
        
        if "picks" in subject_lower or "recommendations" in subject_lower or "packages have delivery updates" in subject_lower or "combined delivery" in subject_lower:
            logging.debug(" -> Skipped: Promotional or generic digest email.")
            continue

        raw_html = extract_body(msg_data['payload'])
        if not raw_html:
            logging.debug(" -> Skipped: No HTML body could be extracted.")
            continue

        # --- 4. AGGRESSIVE HTML TRUNCATION ---
        # Blocks the "You may also like" promotional footer from bleeding into the product extractor
        cutoff_phrases = [
            "you may also like", 
            "more to love", 
            "recommendations", 
            "recommended for you",
            "we think you'll love",
            "top picks",
            "related items"
        ]
        lower_html = raw_html.lower()
        cutoff_index = len(raw_html)
        for phrase in cutoff_phrases:
            idx = lower_html.find(phrase)
            if idx != -1 and idx < cutoff_index:
                cutoff_index = idx
        if cutoff_index != len(raw_html):
            raw_html = raw_html[:cutoff_index]

        soup = BeautifulSoup(raw_html, 'html.parser')
        clean_text = soup.get_text(separator=' ', strip=True)

        order_id = "Unknown"
        for link in soup.find_all('a', href=True):
            match = re.search(r'tradeOrderId=(\d+)', link['href'])
            if match:
                order_id = match.group(1)
                break
        if order_id == "Unknown":
            order_match = re.search(r'(?i)order (?:number|id)?\s*[:#]?\s*(\d{14,16})', clean_text)
            if order_match: order_id = order_match.group(1)
        if order_id == "Unknown":
            subj_order = re.search(r'(\d{14,16})', subject)
            if subj_order: order_id = subj_order.group(1)

        tracking_number = "Unknown"
        tracking_match = re.search(r'([A-Z]{2}\d{9,14}[A-Z]*)', clean_text)
        if tracking_match: tracking_number = tracking_match.group(1)
        if tracking_number == "Unknown":
            subj_track = re.search(r'([A-Z]{2}\d{9,14}[A-Z]*)', subject)
            if subj_track: tracking_number = subj_track.group(1)
        if tracking_number == "Unknown" and "חבילה" in clean_text:
            heb_match = re.search(r'חבילה\s*([A-Z0-9]+)', clean_text)
            if heb_match: tracking_number = heb_match.group(1)

        status = "Unknown"
        if "shipped" in subject_lower: status = "Shipped"
        elif "customs" in subject_lower or "מכס" in subject_lower: status = "At Customs"
        elif "arrived" in subject_lower or "delivered" in subject_lower: status = "Delivered"
        elif "confirmed" in subject_lower: status = "Confirmed"
        elif "departure" in subject_lower or "left" in subject_lower: status = "Left Origin"
        elif "local carrier" in subject_lower: status = "With Local Carrier"
        elif "sorting center" in subject_lower: status = "At Sorting Center"
        elif "transit" in subject_lower: status = "In Transit"
        if status == "Unknown":
            lower_text = clean_text.lower()
            if "local carrier" in lower_text: status = "With Local Carrier"
            elif "cleared customs" in lower_text: status = "Cleared Customs"
            elif "customs" in lower_text: status = "At Customs"
            elif "departure" in lower_text: status = "Left Origin"
            elif "sorting center" in lower_text: status = "At Sorting Center"
            elif "transit" in lower_text: status = "In Transit"
            elif "shipped" in lower_text: status = "Shipped"

        def _is_valid_item_token(tok):
            """Returns True if tok looks like a real product name (not junk)."""
            ll = tok.lower()
            if len(tok) < 10: return False
            if not re.search(r'[a-zA-Z]', tok): return False
            if re.search(r'^(x\d+|\d+x|₪\s*\d+\.\d+|\$\s*\d+\.\d+)$', ll): return False
            # Skip SKU/variant codes like "CCX-708-2020" or "20*20cm"
            if re.search(r'^\w{2,6}-\d', tok) or re.search(r'\d+[*x]\d+', ll): return False
            # Skip package/order tracking IDs (AE040432246, AP00819..., 1120918...)
            if re.search(r'^[A-Z]{2}\d{9,14}[A-Z]*$', tok) or re.search(r'^\d{14,16}$', tok): return False
            # Skip template variables like $item.skuNew
            if tok.startswith('$'): return False
            # Skip address/footer lines
            if any(x in ll for x in ['ship to', 'alibaba.com', 'c/o 26', 'times square',
                                      'hong kong', 'singapore e-commerce']): return False
            # Skip color-only tokens (ALL_CAPS short words like "SKY BLUE", "RED")
            if re.match(r'^[A-Z][A-Z ]{3,}$', tok): return False
            return True

        def _clean_item_name(raw):
            """Strip leading bullet/dash/space from extracted item text."""
            return re.sub(r'^[\.\-\>\s]+', '', raw.strip())

        item_names = []
        for img in soup.find_all('img'):
            alt = img.get('alt', '').strip()
            if alt and len(alt) > 10 and not any(x in alt.lower() for x in ["logo", "icon", "spacer", "aliexpress", "image"]):
                cleaned = _clean_item_name(alt)
                if cleaned not in item_names: item_names.append(cleaned)

        if not item_names:
            for a in soup.find_all('a', href=True):
                href = a['href']
                if not ('/item/' in href or '/product/' in href or 'tradeOrderId=' in href):
                    continue
                link_text = _clean_item_name(a.get_text(separator=' ', strip=True))
                # Extract just the product name part: everything up to the first "..."
                # (AliExpress truncates product names with "..." in these links)
                m = re.search(r'^(.*?\.\.\.)', link_text)
                if m:
                    link_text = m.group(1).strip()
                else:
                    # No truncation marker — strip trailing quantity/variant junk (e.g. "x1 . .")
                    link_text = re.sub(r'\s+x\d+.*$', '', link_text, flags=re.IGNORECASE).strip()
                if not _is_valid_item_token(link_text): continue
                if any(x in link_text.lower() for x in ["view order", "track", "center", "confirm"]): continue
                if link_text not in item_names: item_names.append(link_text)

        if not item_names:
            # Try to isolate just the "Package details" ... "Ship to" section.
            section_text = soup.get_text(separator='|', strip=True)
            lower_section = section_text.lower()
            pkg_start = lower_section.find('package details')
            ship_end = lower_section.find('ship to', pkg_start) if pkg_start != -1 else -1
            if pkg_start != -1 and ship_end != -1:
                pkg_section_chunks = [
                    c.strip() for c in section_text[pkg_start:ship_end].split('|') if c.strip()
                ]
            else:
                pkg_section_chunks = None  # fall through to full-text scan

            if pkg_section_chunks is not None:
                for tok in pkg_section_chunks:
                    if tok.lower() == 'package details': continue
                    if not _is_valid_item_token(tok): continue
                    clean_tok = _clean_item_name(tok)
                    if clean_tok not in item_names: item_names.append(clean_tok)
            else:
                blacklist = [
                    "fast delivery", "free returns", "safe payment", "buyer protection",
                    "help center", "track order", "view order", "track delivery",
                    "track packages", "see order details", "aliexpress", "all rights reserved",
                    "order total", "ship to", "payment method", "subtotal", "shipping",
                    "tax", "discount", "order placed", "has shipped", "you can track",
                    "delivery progress", "package updates", "package details", "your package",
                    "your order", "revital ferster", "revital", "ferster", "check the latest progress",
                    "in global transit", "left the place of departure", "arrived at",
                    "collected by", "left sorting center", "in transit", "out for delivery",
                    "delivery attempt", "customs", "delivery successful", "click below",
                    "you have", "packages on their way", "stay updated", "combined delivery",
                    "download the app", "contact seller", "for your protection",
                    "alibaba.com", "c/o 26", "times square"
                ]
                lines = [t.strip() for t in soup.stripped_strings if t.strip()]
                for line in lines:
                    lower_line = line.lower()
                    if lower_line.startswith("hi ") or lower_line.startswith("dear "): continue
                    if any(b in lower_line for b in blacklist): continue
                    if not _is_valid_item_token(line): continue
                    if re.search(r'\d{2}:\d{2}', line) or re.search(r'\d{2}/\d{2}/\d{4}', line): continue
                    clean_line = _clean_item_name(line)
                    if clean_line not in item_names: item_names.append(clean_line)

        # Collect ALL valid item names (must contain a-z letter), up to 5 items
        all_valid_names = [n for n in item_names if re.search(r'[a-zA-Z]', n)]
        items_to_process = []
        for n in all_valid_names[:5]:
            truncated = n[:34] + "..." if len(n) > 37 else n
            items_to_process.append(truncated)
        if not items_to_process:
            items_to_process = ["Various Items"]

        logging.debug(f" -> Extracted: Order=[{order_id}] Track=[{tracking_number}] Status=[{status}] Items={items_to_process}")

        if status in ["Delivered", "Awaiting confirmation"]:
            logging.debug(" -> Action: Ignored (Item is Delivered).")
            continue

        # Process each item separately. Track which keys this email has claimed so
        # multiple items from the same email don't compete for the same record.
        claimed_keys_this_email = set()
        # When item[0] matches a primary record, record that record's tracking number.
        # Items[1+] use this "canonical tracking" so they find the correct secondary slots
        # even when this email carries an alternate carrier tracking number for the same package.
        canonical_tracking_for_secondaries = None

        for item_idx, item_name in enumerate(items_to_process):
            logging.debug(f"  -> Item [{item_idx}]: [{item_name}]")

            matched_keys = []
            for key, data in consolidated_items.items():
                if key in claimed_keys_this_email:
                    continue

                # --- ORDER ID MATCH (always authoritative) ---
                match_order = (order_id != "Unknown" and data["Order Id"] == order_id)

                # --- TRACKING MATCH ---
                # A record is "primary" if its Order Id is known (it was created as the
                # first item in a package or from an order-level email).
                # A record is "secondary" if Order Id=Unknown but Package number is known
                # (it was created as items[1+] of a multi-item package email).
                #
                # item[0]: may only claim PRIMARY records by tracking.
                # items[1+]: may only claim SECONDARY records by tracking + fuzzy name.
                # This prevents item[0]'s tracking match from sweeping up the secondary
                # slots and triggering an erroneous FUSE that deletes them.
                is_secondary_slot = (data["Order Id"] == "Unknown" and data["Package number"] != "Unknown")

                # For items[1+], use the canonical tracking learned from item[0]'s primary match.
                # This allows linking secondary items to the correct slots even when this email
                # carries an alternate carrier tracking number (AP00819... vs AE040383225).
                effective_tracking = tracking_number
                if item_idx > 0 and canonical_tracking_for_secondaries:
                    effective_tracking = canonical_tracking_for_secondaries

                if item_idx == 0:
                    match_track = (
                        tracking_number != "Unknown"
                        and data["Package number"] == tracking_number
                        and not is_secondary_slot  # only primary records
                    )
                else:
                    # Secondary items match any record with (canonical) tracking + name similarity.
                    # No is_secondary_slot restriction: once a secondary slot gets its own Order Id
                    # (from its shipped email), it should still be findable by canonical tracking.
                    match_track = False
                    if (effective_tracking != "Unknown"
                            and data["Package number"] == effective_tracking
                            and item_name != "Various Items"
                            and data["Item"] != "Various Items"):
                        c_curr = item_name.replace("...", "").strip().lower()
                        c_exist = data["Item"].replace("...", "").strip().lower()
                        if len(c_curr) >= 8 and len(c_exist) >= 8:
                            if c_curr.startswith(c_exist[:10]) or c_exist.startswith(c_curr[:10]):
                                match_track = True

                # --- FUZZY NAME MATCH (orphan-linking) ---
                # Used when at least one side has incomplete identification.
                # Requires either the current email to have order/tracking info,
                # but NOT for promotional emails (no order ID AND no tracking).
                match_item = False
                curr_has_identity = (order_id != "Unknown" or tracking_number != "Unknown")
                if (curr_has_identity
                        and item_name != "Various Items"
                        and data["Item"] != "Various Items"):
                    exist_is_orphan = (data["Order Id"] == "Unknown" or data["Package number"] == "Unknown")
                    if exist_is_orphan:
                        # Tracking must be consistent if both sides know it
                        track_ok = (
                            effective_tracking == "Unknown"
                            or data["Package number"] == "Unknown"
                            or data["Package number"] == effective_tracking
                        )
                        if track_ok:
                            c_curr = item_name.replace("...", "").strip().lower()
                            c_exist = data["Item"].replace("...", "").strip().lower()
                            if len(c_curr) >= 8 and len(c_exist) >= 8:
                                if c_curr.startswith(c_exist[:10]) or c_exist.startswith(c_curr[:10]):
                                    match_item = True

                if match_order or match_track or match_item:
                    if key not in matched_keys:
                        matched_keys.append(key)

            if matched_keys:
                primary_key = matched_keys[0]
                claimed_keys_this_email.add(primary_key)
                logging.debug(f"   -> Merging with existing key [{primary_key}]")

                rec = consolidated_items[primary_key]

                # Re-evaluate match type directly against the primary key record.
                # (post-loop match_order/match_track reflect the last key iterated, not primary_key)
                pk_match_order = (order_id != "Unknown" and rec["Order Id"] == order_id)
                pk_is_secondary = (rec["Order Id"] == "Unknown" and rec["Package number"] != "Unknown")
                pk_match_track = (
                    item_idx == 0
                    and tracking_number != "Unknown"
                    and rec["Package number"] == tracking_number
                    and not pk_is_secondary
                )
                # When item[0] matches by order_id or tracking, record that record's package
                # number as the canonical tracking for this email's secondary items.
                # This lets items[1+] find their slots even when the email carries an alternate
                # carrier tracking number (AP00819... vs AE040383225).
                if item_idx == 0 and (pk_match_order or pk_match_track):
                    if rec["Package number"] != "Unknown":
                        canonical_tracking_for_secondaries = rec["Package number"]

                # Update status and Last update if this email is newer
                try:
                    existing_dt = datetime.strptime(rec["Last update"], '%d/%m/%Y %H:%M')
                    current_dt = datetime.strptime(email_date, '%d/%m/%Y %H:%M')
                    if current_dt > existing_dt and status != "Unknown":
                        rec["Status"] = status
                        rec["Last update"] = email_date
                except ValueError:
                    pass

                # Fill in any Unknown fields regardless of date direction.
                # Only fill Order Id when this is item[0] (email's order_id belongs to first item)
                # or when the match was by order_id (confirmed to be this item's order).
                # For item_idx > 0 with non-order match, the email's order_id is item[0]'s, not ours.
                if rec["Order Id"] == "Unknown" and order_id != "Unknown":
                    if item_idx == 0 or pk_match_order:
                        rec["Order Id"] = order_id
                if rec["Item"] == "Various Items" and item_name != "Various Items":
                    rec["Item"] = item_name
                if rec["Package number"] == "Unknown" and tracking_number != "Unknown":
                    rec["Package number"] = tracking_number
                if rec["Status"] == "Unknown" and status != "Unknown":
                    rec["Status"] = status
                if status == "Confirmed" and rec["Order date"] == "Unknown":
                    rec["Order date"] = email_date

                # Fuse only fully-unidentified records (both Order Id AND Package are Unknown).
                # Records with a known Order Id (even if Package is Unknown) are separate
                # identified purchases and must not be collapsed into the primary record.
                fuse_candidates = [k for k in matched_keys[1:]
                                   if (consolidated_items[k]["Order Id"] == "Unknown"
                                       and consolidated_items[k]["Package number"] == "Unknown")]
                if fuse_candidates:
                    logging.debug(f"   -> FUSING orphan fragments {fuse_candidates} into primary key.")
                    for frag_key in fuse_candidates:
                        frag_data = consolidated_items[frag_key]
                        if rec["Order Id"] == "Unknown" and frag_data["Order Id"] != "Unknown":
                            rec["Order Id"] = frag_data["Order Id"]
                        if rec["Item"] == "Various Items" and frag_data["Item"] != "Various Items":
                            rec["Item"] = frag_data["Item"]
                        if rec["Package number"] == "Unknown" and frag_data["Package number"] != "Unknown":
                            rec["Package number"] = frag_data["Package number"]
                        if rec["Status"] == "Unknown" and frag_data["Status"] != "Unknown":
                            rec["Status"] = frag_data["Status"]
                        t1 = datetime.strptime(rec["Last update"], '%d/%m/%Y %H:%M')
                        t2 = datetime.strptime(frag_data["Last update"], '%d/%m/%Y %H:%M')
                        if t2 > t1:
                            rec["Last update"] = frag_data["Last update"]
                        del consolidated_items[frag_key]
            else:
                # Create new record
                if item_idx == 0:
                    new_key = order_id if order_id != "Unknown" else tracking_number
                else:
                    # Subsequent items in a multi-item package get their own key
                    new_key = f"{tracking_number}_{item_idx}" if tracking_number != "Unknown" else None

                if new_key and new_key != "Unknown":
                    # Avoid key collision
                    if new_key in consolidated_items:
                        new_key = f"{new_key}_{item_idx}"
                    claimed_keys_this_email.add(new_key)
                    logging.debug(f"   -> Created NEW record under key [{new_key}]")
                    # Secondary items in a multi-item package (idx > 0) don't know their own
                    # individual order_id yet — leave it Unknown so it gets filled in when
                    # the item's original "shipped" email is merged via fuzzy name matching.
                    record_order_id = order_id if item_idx == 0 else "Unknown"
                    consolidated_items[new_key] = {
                        "Order date": email_date if status == "Confirmed" else "Unknown",
                        "Order Id": record_order_id,
                        "Item": item_name,
                        "Status": status,
                        "Last update": email_date,
                        "Package number": tracking_number
                    }

    if not consolidated_items:
        print("\nAll parsed items from the last 30 days show as Delivered or Awaiting Confirmation.")
        return

    # Post-processing: merge orphan records (Order Id=Unknown) into canonical records
    # with matching item names. Handles combined-shipment emails (AP alternate carrier)
    # that bundle items from multiple canonical packages, creating duplicate orphan rows.
    orphan_keys = [k for k, v in list(consolidated_items.items())
                   if v["Order Id"] == "Unknown" and v["Item"] != "Various Items"]
    for orphan_key in orphan_keys:
        if orphan_key not in consolidated_items:
            continue
        orphan = consolidated_items[orphan_key]
        c_orphan = orphan["Item"].replace("...", "").strip().lower()
        canon_key = None
        for ck, cd in consolidated_items.items():
            if ck == orphan_key or cd["Order Id"] == "Unknown" or cd["Item"] == "Various Items":
                continue
            c_canon = cd["Item"].replace("...", "").strip().lower()
            if (len(c_orphan) >= 8 and len(c_canon) >= 8
                    and (c_orphan.startswith(c_canon[:10]) or c_canon.startswith(c_orphan[:10]))):
                canon_key = ck
                break
        if canon_key:
            cd = consolidated_items[canon_key]
            try:
                dt_o = datetime.strptime(orphan["Last update"], '%d/%m/%Y %H:%M')
                dt_c = datetime.strptime(cd["Last update"], '%d/%m/%Y %H:%M')
                if dt_o > dt_c and orphan["Status"] != "Unknown":
                    cd["Status"] = orphan["Status"]
                    cd["Last update"] = orphan["Last update"]
            except ValueError:
                pass
            if cd["Package number"] == "Unknown" and orphan["Package number"] != "Unknown":
                cd["Package number"] = orphan["Package number"]
            logging.debug(f"Post-dedup: merged orphan [{orphan_key}] into [{canon_key}]")
            del consolidated_items[orphan_key]

    table_data = []
    for key, data in consolidated_items.items():
        table_data.append([
            data['Order date'], 
            data['Order Id'], 
            data['Item'], 
            data['Status'], 
            data['Last update'], 
            data['Package number']
        ])

    print("\n" + "="*80)
    print("UNDELIVERED ALIEXPRESS ITEMS (Last 30 Days)")
    print("="*80)
    print(tabulate(table_data, headers=["Order date", "Order Id", "Item", "Status", "Last update", "Package number"], tablefmt="github"))
    logging.info("--- Parsing Run Complete ---")

if __name__ == '__main__':
    main()