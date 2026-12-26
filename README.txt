MEDHAANSH TRANSPORT COMPANY - VOICE LR SOFTWARE
SSG Softech Solution

LAPTOP PAR CHALANA (Windows)
1. Python 3.10 ya naya install karein (python.org) - "Add Python to PATH" zaroor tick karein.
2. ZIP extract karein, folder kholein aur run.bat par double-click karein.
   Pehli baar internet chahiye (2-5 minute). Notepad khulega: GEMINI_API_KEY daalkar save karein.
3. Browser mein http://localhost:8501 khulega. Pehli baar apna password banayein.
4. Desktop icon ke liye "Shortcut to Desktop.bat" par double-click karein.
Internet sirf pehli baar aur bolkar form bharne (AI) ke liye chahiye. Haath se LR, PDF, print, bill, report bina internet chalte hain.

SABSE PEHLE YE DEKHEIN
- Company Details > "Pehla G.R. number": agar 00/2026-27/001 purane software mein ban chuki hai to yahan 2 (ya agla number) likhein.
- G.R. number 00/2026-27/001, Booking MTC/BOOK/2026-27/00001 apne aap badhte hain. 1 April se naye saal ka 001 apne aap shuru.

LR
- Bolkar, voice file se, ya haath se bharein. Consignor, Consignee, From, To aur Truck ke dropdown mein purane naam aate hain.
- Party ka GSTIN + address ek baar daalne par yaad rehta hai. Ek company ki alag state ki branch (alag GSTIN) alag yaad rehti hai.
- Charged Wt khaali chhodein to Actual hi chhapta hai. Rate daalein to Freight apne aap banta hai.
- Freight type, Invoice No., PO No., Value aur Insurance bharne par hi LR par chhapte hain; khaali ho to LR bilkul aapki copy jaisi.
- Saved LR mein kuch badalkar save karein to Version v1 se v2 ho jaata hai. Sirf dobara print par nahi badalta.
- "DUPLICATE / REPRINT": Saved LR se nikalne par lagta hai (tick hata sakte hain), nayi LR par nahi lagta.
- LR PDF 1 copy ya 4 copies (Consignee, Consignor, Driver, Transporter).

TRUCK REPORT
- Menu > Truck Report > truck number chunein. Us truck ki saari LR, maal, packages, weight, freight, advance, balance dikhega.
- Aakhri load / ek date / dates ke beech / sab LR. PDF, Excel aur Print. Driver ko dena ho to freight chhupa sakte hain.
- RJ14GL7466 aur "RJ 14 GL 7466" ek hi truck maana jaata hai.

BAAKI
- Bill: ek ya kai LR ka ek bill, GST (RCM 5%) ya Non GST. Saved Bills, Parties, LR Register (Excel), Reports (din / mahina / saal).
- Data lr.db file mein rehta hai. Backup ke liye is file ko copy karte rahein.
- Password bhool jaayein to .streamlit\secrets.toml mein MASTER_PASSWORD daalkar kholein.

ONLINE CHALANA (Streamlit Cloud)
- Saari files GitHub par daalein. secrets.toml aur lr.db GitHub par KABHI na daalein.
- SUPABASE_SETUP.txt ke hisaab se table banayein. Company Details mein online link daalne par LR par "Scan to open LR" QR bhi aata hai.

UPDATE: sirf app.py badlein. lr.db aur .streamlit\secrets.toml ko mat chhedein.
