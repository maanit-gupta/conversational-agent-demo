"""Hindi and Hinglish versions of the server's own sentences.

Sarvam normally words the reply. When it can't (offline, over budget, a failed call), the
template text is spoken instead. The server builds that text in English; this catalogue
turns it, sentence by sentence, into Hindi or Hinglish. Other languages get the English.

`{name}` stands for a value kept as it is; `{w_...}` is a value from the small word list
below; `{p_...}` is a list of prices ("₹260 at Punjabi Tadka and ₹280 at Tandoor Express").
A new sentence in selling.py, dialogue.py, actions.py or pipeline.py needs a line here;
tests/conftest.py fails any test whose reply is missing one.
"""

import re

_INDEX = {"hi-IN": 0, "hinglish": 1}

# English word: (Hindi, Hinglish)
_WORDS = {
    "dairy": ("डेयरी", "dairy"), "nuts": ("मेवे", "nuts"), "gluten": ("ग्लूटेन", "gluten"),
    "mustard": ("सरसों", "sarson"), "soy": ("सोया", "soya"), "egg": ("अंडा", "egg"), "sesame": ("तिल", "til"),
    "non-veg": ("नॉन-वेज", "non-veg"), "veg": ("वेज", "veg"),
    "not spicy": ("तीखा नहीं", "teekha nahi"), "medium-hot": ("मध्यम तीखा", "medium teekha"),
    "very hot": ("बहुत तीखा", "bahut teekha"), "mild": ("कम तीखा", "kam teekha"),
    "medium": ("मध्यम", "medium"), "hot": ("तीखा", "teekha"),
    "cash": ("कैश", "cash"), "UPI": ("यूपीआई", "UPI"),
    "Order confirmed": ("ऑर्डर कन्फ़र्म हो गया", "Order confirm ho gaya"),
    "Being prepared": ("खाना बन रहा है", "Khana ban raha hai"), "Picked up": ("ऑर्डर निकल चुका है", "Order nikal chuka hai"),
    "Arriving soon": ("बस पहुँचने वाला है", "Bas pahunchne wala hai"), "Delivered": ("डिलीवर हो गया", "Deliver ho gaya"),
    "Driver assigned": ("ड्राइवर तय हो गया", "Driver mil gaya"), "Driver on the way": ("ड्राइवर रास्ते में है", "Driver raaste mein hai"),
    "Driver has arrived": ("ड्राइवर पहुँच गया है", "Driver pahunch gaya hai"), "On trip": ("सफ़र चल रहा है", "Trip chal rahi hai"),
    "Trip completed": ("सफ़र पूरा हुआ", "Trip poori ho gayi"), "Cancelled": ("कैंसल हो चुका है", "Cancel ho chuka hai"),
    "Ticket opened": ("शिकायत दर्ज है", "Ticket khula hai"), "Being reviewed": ("जाँच चल रही है", "Review chal raha hai"),
    "Resolved": ("हल हो गया", "Solve ho gaya"),
    "or": ("या", "ya"), "and": ("और", "aur"),
}

# (English, Hindi, Hinglish). Earlier lines win, so the more specific ones come first.
_CATALOGUE = [
    # questions
    ("Where should the cab pick you up?", "कैब आपको कहाँ से लेने आए?", "Cab aapko kahan se pick kare?"),
    ("Where would you like to go?", "आपको कहाँ जाना है?", "Aapko kahan jaana hai?"),
    ("What would you like to eat?", "आप क्या खाना चाहेंगे?", "Aap kya khana chahenge?"),
    ("How many would you like?", "कितने चाहिए?", "Kitne chahiye?"),
    ("Which restaurant should it come from, or what address should I deliver to?",
     "किस रेस्टोरेंट से मँगवाना है, या किस पते पर पहुँचाना है?", "Kis restaurant se mangwana hai, ya kis address par deliver karna hai?"),
    ("What went wrong?", "क्या दिक्कत हुई?", "Kya problem hui?"),
    ("How many people are travelling, and how many bags?", "कितने लोग जाएँगे, और कितने बैग हैं?", "Kitne log jaayenge, aur kitne bags hain?"),
    ("Which terminal should I pick you up from?", "आपको किस टर्मिनल से पिकअप करूँ?", "Aapko kis terminal se pick up karoon?"),
    ("And how many bags will you have?", "और आपके पास कितने बैग होंगे?", "Aur aapke paas kitne bags honge?"),
    ("How many people are travelling?", "कितने लोग जा रहे हैं?", "Kitne log ja rahe hain?"),
    ("Would you like the cab right now?", "क्या आपको कैब अभी चाहिए?", "Kya aapko cab abhi chahiye?"),
    ("Would you like to pay by cash or UPI?", "क्या आप कैश या UPI से भुगतान करेंगे?", "Kya aap cash ya UPI se pay karenge?"),
    ("Is this for now, or later?", "कैब अभी चाहिए या बाद में?", "Cab abhi chahiye ya baad mein?"),
    ("If later, what time?", "बाद में, तो कितने बजे?", "Baad mein, toh kitne baje?"),
    ("Do you have a budget in mind?", "क्या आपका कोई बजट है?", "Aapka koi budget hai kya?"),
    ("Do you have a budget in mind, delivery included?", "डिलीवरी मिलाकर आपका कोई बजट है?", "Delivery milakar aapka koi budget hai kya?"),
    ("It's fine to skip this.", "न बताना चाहें तो भी ठीक है।", "Na batana ho toh bhi theek hai."),
    ("What time should the cab come?", "कैब कितने बजे आए?", "Cab kitne baje aaye?"),
    ("Are you veg or non-veg, and do you have any allergies?", "आप वेज खाते हैं या नॉन-वेज, और क्या किसी चीज़ से एलर्जी है?",
     "Aap veg khaate hain ya non-veg, aur kisi cheez se allergy hai kya?"),
    ("How spicy would you like it: mild, medium or hot?", "कितना तीखा चाहिए: कम, मध्यम या ज़्यादा?", "Kitna teekha chahiye: mild, medium ya hot?"),
    ("Any note for the delivery, and will you pay by cash or UPI?", "डिलीवरी के लिए कुछ कहना है, और पेमेंट कैश से करेंगे या यूपीआई से?",
     "Delivery ke liye koi note hai, aur payment cash se karenge ya UPI se?"),
    ("What address should I deliver to?", "किस पते पर पहुँचाना है?", "Kis address par deliver karna hai?"),
    # cab types and the upgrade
    ("For ₹{d} more you can take the {v} ({m}), ₹{f}.", "₹{d} और देकर आप {v} ({m}) ले सकते हैं, किराया ₹{f}।",
     "₹{d} aur dekar aap {v} ({m}) le sakte hain, kiraya ₹{f}."),
    ("For ₹{d} less you can take the {v} ({m}), ₹{f}.", "₹{d} कम में आप {v} ({m}) ले सकते हैं, किराया ₹{f}।",
     "₹{d} kam mein aap {v} ({m}) le sakte hain, kiraya ₹{f}."),
    ("The lowest fare of all, for up to three people with one bag.", "सबसे कम किराया, तीन लोगों और एक बैग तक के लिए।",
     "Sabse kam kiraya, teen logon aur ek bag tak ke liye."),
    ("A compact car that takes four people and two bags.", "छोटी कार, जिसमें चार लोग और दो बैग आ जाते हैं।",
     "Compact car, jisme chaar log aur do bags aa jaate hain."),
    ("A bigger car with room for three bags.", "बड़ी कार, जिसमें तीन बैग की जगह है।", "Badi car, jisme teen bags ki jagah hai."),
    ("Our biggest: six seats and room for five bags.", "हमारी सबसे बड़ी कार: छह सीटें और पाँच बैग की जगह।",
     "Hamari sabse badi car: chhe seats aur paanch bags ki jagah."),
    ("Shall I switch you to it?", "क्या मैं यही कर दूँ?", "Isme badal doon kya?"),
    ("No single cab takes that many.", "एक कैब में इतने लोग या बैग नहीं आएँगे।", "Ek cab mein itne log ya bags nahi aayenge."),
    ("The biggest, the {v}, seats {n} with {b} bags.", "सबसे बड़ी, {v}, में {n} लोग और {b} बैग आते हैं।", "Sabse badi, {v}, mein {n} log aur {b} bags aate hain."),
    ("Can fewer people or bags travel?", "क्या लोग या बैग कम हो सकते हैं?", "Kya log ya bags kam ho sakte hain?"),
    ("The {v} can't take that many people or bags.", "{v} में इतने लोग या बैग नहीं आएँगे।", "{v} mein itne log ya bags nahi aayenge."),
    ("I can tell you the fare once I know the pickup and drop.", "पिकअप और ड्रॉप बता दें तो मैं किराया बता दूँगी।",
     "Pickup aur drop bata dein toh main kiraya bata dungi."),
    ("The fares for this trip: {fares}.", "इस सफ़र के किराये: {fares}।", "Is trip ke kiraye: {fares}."),
    # recommended dishes (before the cab line, which is looser)
    ("I'd suggest the {n} from {r} at ₹{p} plus delivery, a favourite.", "मेरी सलाह है {r} का {n}, ₹{p} और डिलीवरी अलग। यह काफ़ी पसंद किया जाता है।",
     "Mera suggestion hai {r} ka {n}, ₹{p} plus delivery. Ye kaafi pasand kiya jaata hai."),
    ("I'd suggest the {n} from {r} at ₹{p} plus delivery.", "मेरी सलाह है {r} का {n}, ₹{p} और डिलीवरी अलग।", "Mera suggestion hai {r} ka {n}, ₹{p} plus delivery."),
    ("I'd suggest the {n} from {r} at ₹{p}, which is over your budget with delivery, a favourite.",
     "मेरी सलाह है {r} का {n}, ₹{p}। डिलीवरी मिलाकर यह आपके बजट से ऊपर है।", "Mera suggestion hai {r} ka {n}, ₹{p}. Delivery milakar ye aapke budget se upar hai."),
    ("I'd suggest the {n} from {r} at ₹{p}, which is over your budget with delivery.",
     "मेरी सलाह है {r} का {n}, ₹{p}। डिलीवरी मिलाकर यह आपके बजट से ऊपर है।", "Mera suggestion hai {r} ka {n}, ₹{p}. Delivery milakar ye aapke budget se upar hai."),
    ("I'd suggest the {v} at ₹{f}, which is over your budget.", "मेरी सलाह है {v}, ₹{f} में। यह आपके बजट से ऊपर है।",
     "Mera suggestion hai {v}, ₹{f} mein. Ye aapke budget se upar hai."),
    ("I'd suggest the {v} at ₹{f}.", "मेरी सलाह है {v}, ₹{f} में।", "Mera suggestion hai {v}, ₹{f} mein."),
    ("Which one would you like?", "आप कौन सी लेंगे?", "Aap kaunsi lenge?"),
    ("Which would you like?", "आप क्या लेंगे?", "Aap kya lenge?"),
    ("I can't find a dish on our menus that fits that.", "हमारे मेन्यू में ऐसी कोई डिश नहीं मिली।", "Hamare menu mein aisi koi dish nahi mili."),
    ("Is there something you'd like to try?", "क्या आप कुछ और लेना चाहेंगे?", "Kuch aur try karna chahenge?"),
    ("Which one, or shall I pick the cheaper?", "कहाँ से मँगवाऊँ, या सस्ता वाला चुन लूँ?", "Kahan se mangwaoon, ya sasta wala chun loon?"),
    # the quotes read back
    ("{m} ({v}) from {a} to {b} at {t}, about {k} km: ₹{f}, paying by {w_p}.",
     "{a} से {b} तक {m} ({v}), समय {t}, करीब {k} किलोमीटर: ₹{f}, पेमेंट {w_p} से।", "{a} se {b} tak {m} ({v}), time {t}, kareeb {k} km: ₹{f}, payment {w_p} se."),
    ("{m} ({v}) from {a} to {b}, about {k} km: ₹{f}, paying by {w_p}.",
     "{a} से {b} तक {m} ({v}), करीब {k} किलोमीटर: ₹{f}, पेमेंट {w_p} से।", "{a} se {b} tak {m} ({v}), kareeb {k} km: ₹{f}, payment {w_p} se."),
    ("{i} from {r}, plus ₹{d} delivery: ₹{t} in all, paying by {w_p}.",
     "{r} से {i}, डिलीवरी ₹{d}: कुल ₹{t}, पेमेंट {w_p} से।", "{r} se {i}, delivery ₹{d}: total ₹{t}, payment {w_p} se."),
    ("Spice: {w_s}.", "तीखापन: {w_s}।", "Spice: {w_s}."),
    ("Note for the driver: {n}.", "ड्राइवर के लिए नोट: {n}।", "Driver ke liye note: {n}."),
    ("Note for the delivery: {n}.", "डिलीवरी के लिए नोट: {n}।", "Delivery ke liye note: {n}."),
    ("Shall I book it?", "क्या मैं बुक कर दूँ?", "Book kar doon?"),
    ("Would you still like me to book the {v}?", "क्या {v} ही बुक कर दूँ?", "{v} hi book kar doon?"),
    ("Would you like to switch to the {v}?", "क्या आप {v} लेना चाहेंगे?", "{v} lena chahenge?"),
    ("Shall I place the order?", "क्या मैं ऑर्डर कर दूँ?", "Order kar doon?"),
    # allergies and diet
    ("Our menus don't list {w_a}.", "हमारे मेन्यू में {w_a} की जानकारी नहीं है।", "Hamare menu mein {w_a} ki jaankari nahi hai."),
    ("The kitchen can't guarantee any dish is free of {w_a}.", "किचन गारंटी नहीं दे सकता कि किसी डिश में {w_a} बिल्कुल नहीं है।",
     "Kitchen guarantee nahi de sakta ki kisi dish mein {w_a} bilkul nahi hai."),
    ("{n} lists {w_a} and is non-veg.", "{n} में {w_a} है और यह नॉन-वेज है।", "{n} mein {w_a} hai aur ye non-veg hai."),
    ("{n} lists {w_a}.", "{n} में {w_a} है।", "{n} mein {w_a} hai."),
    ("{n} is non-veg.", "{n} नॉन-वेज है।", "{n} non-veg hai."),
    ("Do you still want it?", "क्या फिर भी चाहिए?", "Phir bhi chahiye?"),
    ("{n} is {w_v}, {w_s}, and lists {w_a}: {p_x}.", "{n} {w_v} है, {w_s}, और इसमें {w_a} है: {p_x}।", "{n} {w_v} hai, {w_s}, aur isme {w_a} hai: {p_x}."),
    ("{n} is {w_v}, {w_s}, with no allergens listed: {p_x}.", "{n} {w_v} है, {w_s}, मेन्यू में कोई एलर्जी वाली चीज़ नहीं लिखी: {p_x}।",
     "{n} {w_v} hai, {w_s}, menu mein koi allergen nahi likha: {p_x}."),
    ("{n} is {p_x}.", "{n}: {p_x}।", "{n}: {p_x}."),
    # food offers
    ("Your total is ₹{t} with delivery.", "डिलीवरी मिलाकर कुल ₹{t} हुए।", "Delivery milakar total ₹{t} hua."),
    ("Shall I add a {n} for ₹{p}?", "क्या ₹{p} में {n} भी जोड़ दूँ?", "₹{p} mein {n} bhi add kar doon?"),
    ("I can take off the {n} and save ₹{d}.", "{n} हटा दूँ तो ₹{d} बचेंगे।", "{n} hata doon toh ₹{d} bachenge."),
    ("Shall I?", "हटा दूँ?", "Hata doon?"),
    ("For ₹{d} less you can have {n} from {r}, ₹{p}, instead of {o}.", "₹{d} कम में {o} की जगह {r} का {n} मिल सकता है, ₹{p} में।",
     "₹{d} kam mein {o} ki jagah {r} ka {n} mil sakta hai, ₹{p} mein."),
    ("Shall I switch it?", "क्या बदल दूँ?", "Badal doon?"),
    ("Shall I make that change?", "क्या यह बदलाव कर दूँ?", "Ye change kar doon?"),
    ("Would you like to order it?", "क्या आप इसे ऑर्डर करना चाहेंगे?", "Ise order karna chahenge?"),
    # notes
    ("We don't deliver from {r}.", "हम {r} से डिलीवरी नहीं करते।", "Hum {r} se deliver nahi karte."),
    ("We don't have {n} on our menus.", "हमारे मेन्यू में {n} नहीं है।", "Hamare menu mein {n} nahi hai."),
    ("{r} doesn't have {n}.", "{r} में {n} नहीं मिलता।", "{r} mein {n} nahi milta."),
    ("{n} isn't on {r}'s menu, so I've left it out.", "{n} {r} के मेन्यू में नहीं है, इसलिए हटा दिया है।", "{n} {r} ke menu mein nahi hai, isliye hata diya hai."),
    ("That's from {r}.", "यह {r} से आएगा।", "Ye {r} se aayega."),
    ("That's ₹{d} over your budget.", "यह आपके बजट से ₹{d} ऊपर है।", "Ye aapke budget se ₹{d} upar hai."),
    ("That is already the lowest price for that kind of dish.", "ऐसी डिश का यही सबसे कम दाम है।", "Aisi dish ka yahi sabse kam daam hai."),
    ("That is already the lowest fare that fits this trip.", "इस सफ़र के लिए यही सबसे कम किराया है।", "Is trip ke liye yahi sabse kam kiraya hai."),
    # cancelling and changing
    ("I can't find an order to cancel.", "कैंसल करने के लिए कोई ऑर्डर नहीं मिला।", "Cancel karne ke liye koi order nahi mila."),
    ("I can't find a booked ride to cancel.", "कैंसल करने के लिए कोई राइड नहीं मिली।", "Cancel karne ke liye koi ride nahi mili."),
    ("The trip on {id} has already started or finished, so it can't be cancelled.", "{id} का सफ़र शुरू या पूरा हो चुका है, इसलिए कैंसल नहीं हो सकता।",
     "{id} ki trip shuru ya poori ho chuki hai, isliye cancel nahi ho sakti."),
    ("Order {id} has already left the kitchen, so it can't be cancelled.", "ऑर्डर {id} किचन से निकल चुका है, इसलिए कैंसल नहीं हो सकता।",
     "Order {id} kitchen se nikal chuka hai, isliye cancel nahi ho sakta."),
    ("If something went wrong, tell me and I'll raise a complaint.", "कोई दिक्कत हुई हो तो बताइए, मैं शिकायत दर्ज कर दूँगी।",
     "Koi problem hui ho toh bataiye, main complaint darj kar dungi."),
    ("I've cancelled your ride {id}.", "आपकी राइड {id} कैंसल कर दी है।", "Aapki ride {id} cancel kar di hai."),
    ("I've cancelled your order {id}.", "आपका ऑर्डर {id} कैंसल कर दिया है।", "Aapka order {id} cancel kar diya hai."),
    ("I've cancelled ride {id} so we can change it.", "बदलाव के लिए राइड {id} कैंसल कर दी है।", "Change karne ke liye ride {id} cancel kar di hai."),
    ("Anything else?", "और कुछ?", "Aur kuch?"),
    ("What would you like to change about your ride?", "राइड में क्या बदलना है?", "Ride mein kya change karna hai?"),
    ("Okay, nothing is booked.", "ठीक है, कुछ भी बुक नहीं किया है।", "Theek hai, kuch bhi book nahi kiya hai."),
    ("I don't see {n} in your order.", "आपके ऑर्डर में {n} नहीं है।", "Aapke order mein {n} nahi hai."),
    ("Which item should I take off, or shall I cancel all of it?", "कौन सी चीज़ हटाऊँ, या पूरा ऑर्डर कैंसल कर दूँ?", "Kaunsa item hataoon, ya poora order cancel kar doon?"),
    ("Order {id} is already placed, so I can't take one item off.", "ऑर्डर {id} हो चुका है, इसलिए एक चीज़ नहीं हटा सकते।",
     "Order {id} place ho chuka hai, isliye ek item nahi hata sakte."),
    ("Shall I cancel the whole order?", "क्या पूरा ऑर्डर कैंसल कर दूँ?", "Poora order cancel kar doon?"),
    ("Order {id} is already placed, so I can't change it.", "ऑर्डर {id} हो चुका है, इसलिए बदल नहीं सकते।", "Order {id} place ho chuka hai, isliye change nahi ho sakta."),
    ("I can cancel it while it is being prepared, and take a new one.", "जब तक खाना बन रहा है, इसे कैंसल करके नया ऑर्डर ले सकते हैं।",
     "Jab tak khana ban raha hai, ise cancel karke naya order le sakte hain."),
    # button taps that change nothing
    ("There's nothing waiting to be confirmed.", "अभी कन्फ़र्म करने के लिए कुछ नहीं है।", "Abhi confirm karne ke liye kuch nahi hai."),
    ("That booking can't be cancelled from here.", "यह बुकिंग यहाँ से कैंसल नहीं हो सकती।", "Ye booking yahan se cancel nahi ho sakti."),
    ("There's nothing to cancel.", "कैंसल करने के लिए कुछ नहीं है।", "Cancel karne ke liye kuch nahi hai."),
    ("That option isn't available.", "यह विकल्प उपलब्ध नहीं है।", "Ye option available nahi hai."),
    ("I can't set that preference.", "यह पसंद सेट नहीं हो सकती।", "Ye preference set nahi ho sakti."),
    ("Okay, noted.", "ठीक है, नोट कर लिया।", "Theek hai, note kar liya."),
    ("I do need that one to go on.", "आगे बढ़ने के लिए यह जानकारी ज़रूरी है।", "Aage badhne ke liye ye jaankari zaroori hai."),
    ("That quantity can't be changed.", "यह मात्रा नहीं बदल सकती।", "Ye quantity change nahi ho sakti."),
    ("That item isn't in the cart.", "यह चीज़ कार्ट में नहीं है।", "Ye item cart mein nahi hai."),
    ("There's no offer right now.", "अभी कोई ऑफ़र नहीं है।", "Abhi koi offer nahi hai."),
    # after something fired
    ("Sorry about that.", "इसके लिए माफ़ कीजिए।", "Iske liye sorry."),
    ("I've opened ticket {id}.", "मैंने शिकायत {id} दर्ज कर दी है।", "Maine ticket {id} khol diya hai."),
    ("Refund for the affected items.", "खराब चीज़ों का रिफ़ंड मिलेगा।", "Kharab items ka refund milega."),
    ("₹100 credit for the delay.", "देरी के लिए ₹100 क्रेडिट मिलेगा।", "Delay ke liye ₹100 credit milega."),
    ("Free replacement or a refund for the item.", "उस चीज़ के बदले नई चीज़ या रिफ़ंड मिलेगा।", "Us item ka free replacement ya refund milega."),
    ("Fare review and a refund of the extra amount.", "किराये की जाँच होगी और ज़्यादा लिए पैसे वापस मिलेंगे।", "Kiraye ka review hoga aur extra paisa wapas milega."),
    ("Complaint filed against the driver and a ₹100 credit.", "ड्राइवर की शिकायत दर्ज हुई है और ₹100 क्रेडिट मिलेगा।", "Driver ki complaint darj ho gayi hai aur ₹100 credit milega."),
    ("Refund to your original payment method in 3 to 5 working days.", "3 से 5 कामकाजी दिनों में पैसे उसी पेमेंट तरीके में वापस आ जाएँगे।",
     "3 se 5 working days mein refund usi payment method mein aa jayega."),
    ("Free replacement sent today.", "नई चीज़ आज ही मुफ़्त भेजी जाएगी।", "Free replacement aaj hi bheja jayega."),
    ("Case review by our support team.", "हमारी सपोर्ट टीम इसकी जाँच करेगी।", "Hamari support team ise review karegi."),
    ("Your order {id} is confirmed and should arrive in about {n} minutes.", "आपका ऑर्डर {id} कन्फ़र्म हो गया है और करीब {n} मिनट में पहुँच जाएगा।",
     "Aapka order {id} confirm ho gaya hai aur kareeb {n} minute mein pahunch jayega."),
    ("Booked!", "बुक हो गया!", "Book ho gaya!"),
    ("{d} in {v} will reach you in about {n} minutes.", "{d} {v} में करीब {n} मिनट में पहुँचेंगे।", "{d} {v} mein kareeb {n} minute mein pahunchenge."),
    ("{d} in {v} will pick you up at {t}.", "{d} {v} में आपको लेने आएँगे, समय {t}।", "{d} {v} mein aapko lene aayenge, time {t}."),
    ("Connecting you to a person now.", "अभी आपको हमारे साथी से जोड़ रही हूँ।", "Abhi aapko hamare agent se connect kar rahi hoon."),
    ("You're number {n} in the queue.", "कतार में आपका नंबर {n} है।", "Queue mein aapka number {n} hai."),
    ("Sorry, something went wrong.", "माफ़ कीजिए, कुछ गड़बड़ हो गई।", "Sorry, kuch gadbad ho gayi."),
    ("Please try again.", "कृपया फिर से कोशिश करें।", "Please phir se try kijiye."),
    ("Sorry, I didn't catch that.", "माफ़ कीजिए, मैं समझ नहीं पाई।", "Sorry, main samajh nahi paayi."),
    ("Could you say it again?", "क्या आप फिर से कहेंगे?", "Phir se bolenge?"),
    ("I can't find a recent order or ride to track yet.", "अभी ट्रैक करने के लिए कोई ऑर्डर या राइड नहीं मिली।", "Abhi track karne ke liye koi order ya ride nahi mili."),
    ("About {n} minutes left.", "करीब {n} मिनट बाकी हैं।", "Kareeb {n} minute baaki hain."),
    ("Could you tell me a bit more?", "क्या आप थोड़ा और बताएँगे?", "Thoda aur batayenge?"),
    ("How can I help?", "मैं कैसे मदद करूँ?", "Main kaise madad karoon?"),
    ("I can order food, book a cab or sort out a complaint.", "मैं खाना ऑर्डर कर सकती हूँ, कैब बुक कर सकती हूँ या शिकायत सुलझा सकती हूँ।",
     "Main khana order kar sakti hoon, cab book kar sakti hoon ya complaint solve kar sakti hoon."),
    *[(f"{label}: {{x}}.", hindi + ": {x}।", hinglish + ": {x}.") for label, (hindi, hinglish) in _WORDS.items() if label[0].isupper() and label != "UPI"],
]


def _compile(english: str) -> re.Pattern:
    out = re.escape(english)
    for name in re.findall(r"\{(\w+)\}", english):
        # Money is digits only, which keeps a pattern from running over other sentences.
        value = r"[\d,.]*\d" if f"₹{{{name}}}" in english else r".+?"
        if name.startswith("w_"):
            value = r"[^.:₹]+?"
        elif name.startswith("p_"):
            value = r"₹\d+ at .+?"
        out = out.replace(re.escape(f"{{{name}}}"), f"(?P<{name}>{value})", 1)
    return re.compile(out + r"(?=\s|$)")


_COMPILED = [(_compile(english), forms) for english, *forms in _CATALOGUE]
_WORD = re.compile(r"(?<![\w-])(" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True)) + r")(?![\w-])")
_PRICE = re.compile(r"₹(\d+) at (.+?)(?: and (?=₹)|$)")


def _value(name: str, value: str, i: int) -> str:
    if name.startswith("w_"):
        return _WORD.sub(lambda m: _WORDS[m[1]][i], value)
    if name.startswith("p_"):
        at = ("पर", "par")[i]
        return ", ".join(f"{place} {at} ₹{price}" for price, place in _PRICE.findall(value))
    return value


def translate(text: str, language: str) -> str:
    """The server's English in Hindi or Hinglish. A sentence not in the catalogue stays English."""
    return _walk(text, language)[0]


def untranslated(text: str, language: str = "hi-IN") -> list[str]:
    """The sentences of `text` that have no line in the catalogue."""
    return _walk(text, language)[1]


def _walk(text: str, language: str) -> tuple[str, list[str]]:
    if language not in _INDEX:
        return text, []
    i, pos, out, left = _INDEX[language], 0, [], []
    while pos < len(text):
        # A value in {braces} can hold several sentences by mistake, so the shortest match wins.
        hits = [(m.end(), n, m, forms) for n, (pattern, forms) in enumerate(_COMPILED) if (m := pattern.match(text, pos))]
        if hits:
            end, _, m, forms = min(hits, key=lambda h: h[:2])
            values = {k: _value(k, v, i) for k, v in m.groupdict().items()}
            out.append(forms[i].format(**values))
        else:
            stop = re.compile(r"[.?!](?=\s)").search(text, pos)
            end = stop.end() if stop else len(text)
            out.append(text[pos:end])
            left.append(text[pos:end])
        pos = end + len(text[end:]) - len(text[end:].lstrip())
    return " ".join(out), left
