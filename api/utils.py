#import hashlib
#import io
#from gtts import gTTS
# from azure.storage.blob import BlobServiceClient
# from django.conf import settings

"""
def get_or_create_audio_blob(text_content):
    # 1. Create a unique filename based on the text
    
    # We use MD5 to ensure the same text always produces the same filename
    text_hash = hashlib.md5(text_content.strip().lower().encode('utf-8')).hexdigest()
    blob_name = f"tts_cache/{text_hash}.mp3"

    # 2. Initialize Azure Client
    blob_service_client = BlobServiceClient.from_connection_string(settings.AZURE_STORAGE_CONN_STRING)
    blob_client = blob_service_client.get_blob_client(container="audio-uploads", blob=blob_name)

    # 3. Check if it exists (The "Cache Hit")
    if blob_client.exists():
        return blob_client.url

    # 4. If not exists, Generate (The "Cache Miss")
    tts = gTTS(text=text_content, lang='en')
    mp3_fp = io.BytesIO()
    tts.write_to_fp(mp3_fp)
    mp3_fp.seek(0)

    # 5. Upload to Azure
    blob_client.upload_blob(mp3_fp, blob_type="BlockBlob", overwrite=True)
    
    return blob_client.url
"""

def check_cloze(user_answer, answer_key, options):
    # Placeholder function to check cloze answers
    # print("in check_cloze_answer... user_answer:", user_answer, " answer_key:", answer_key)
    #error = False
    total_score = 0
    answer_key_parts = [part.strip() for part in answer_key.split('/')]
    user_answer_parts = [part.strip() for part in user_answer.split('/')]

    # A key with a different number of parts than the student's blanks is the question's fault (e.g. a
    # blank left out when it was made): the answers can't be matched to their blanks, so every blank
    # is marked wrong (score 0), one result per blank, for the student's explanation to show.
    if len(user_answer_parts) != len(answer_key_parts):
        print(f"check_cloze: the answer key has {len(answer_key_parts)} parts for {len(user_answer_parts)} "
              f"blanks: marked wrong. answer_key={answer_key!r}")
        return [{
            "user_answer": user_part,
            "answer_key": answer_key_parts[i] if i < len(answer_key_parts) else "",
            "error_flag": True,
            "score": 0,
        } for i, user_part in enumerate(user_answer_parts)]

    # Collect detailed comparison information
    cloze_question_results = []
    for user_part, answer_part in zip(user_answer_parts, answer_key_parts):
        # who*that/smart*intelligent
        #print("Comparing user_part:", user_part, " with answer_part:", answer_part)
        user_part = user_part.strip()
        score = 0
        error = False
        # if answer part contains an asterisk, it means that there are multiple correct answers 
        # separated by asterisks
        if '*' in answer_part:
            possible_answers = [ans.strip() for ans in answer_part.split('*')]
            if user_part not in possible_answers:
                error = True
            else:
                score += 5
        else:
            if user_part != answer_part:
                error = True
            else:
                score += 5
                
        total_score += score
        cloze_question_results.append({
            "user_answer": user_part,
            "answer_key": answer_part,
            "error_flag": error,
            "score": score,
        })
    
    return cloze_question_results
            
def check_button_select(user_answer, answer_key, options):
    # Placeholder function to check button select answers
    #print("in check_button_select... user_answer:", user_answer, " answer_key:", answer_key)
    error = True
    score = 0
    if user_answer.strip().lower() == answer_key.strip().lower():
        score += 5
        error = False
        
    #print("button select result... error:", error, " score:", score)
    return {"error_flag": error, "score": score}
    #return user_answer.strip().lower() == answer_key.strip().lower()

def check_radio(user_answer, answer_key, options):
    #print("in check_radio... user_answer:", user_answer, " answer_key:", answer_key)
    error = True
    score = 0
    if user_answer.strip().lower() == answer_key.strip().lower():
        score += 5
        error = False
        
    #print("check_radio  result... error:", error, " score:", score)
    return {"error_flag": error, "score": score}
    #return user_answer.strip().lower() == answer_key.strip().lower()

def check_checkbox(user_answer, answer_key, options):
    # Placeholder function to check checkbox answers
    # checkbox has multiple correct answers
    # user answer is a string separated by slashes
    # answer key is a string separated by slashes
    
    error = True
    # iterate through each answer in the answer key
    # and ensure that each answer key is in the user answer
    score = 0
    answer_key_parts = [part.strip().lower() for part in answer_key.split('/')]
    #print("answer_key_parts:", answer_key_parts)
   
    user_answer_parts = [part.strip().lower() for part in user_answer.split('/')]
    #print("user_answer_parts:", user_answer_parts)
    
    all_correct = True
    for answer_key_part in answer_key_parts:
        if answer_key_part not in user_answer_parts:
            all_correct = False
            
    if all_correct:
        error = False
            
    #print("check_checkbox  result... error:", error, " score:", score, " all_correct:", all_correct)
    return {"error_flag": error, "score": score}

    #return user_answer.strip().lower() == answer_key.strip().lower()

def check_words_scramble(user_answer, answer_key, options):
    # user_answer and answer_key are strings separated by slashes
    user_answer_parts = [part.strip().lower() for part in user_answer.split('/')]
    answer_key_parts = [part.strip().lower() for part in answer_key.split('/')]
    
    # if lengths of the two parts are not the same, 
    if len(user_answer_parts) != len(answer_key_parts):
        return {"error_flag": True, "score": 0}
    
    # go through each part and compare, element by element
    error = False
    score = 0
    for user_part, answer_part in zip(user_answer_parts, answer_key_parts):
        if user_part == answer_part:
            score += 5
        else:
            error = True
            
    return {"error_flag": error, "score": score}

    #return user_answer.strip().lower() == answer_key.strip().lower()

def check_speech_recognition(user_answer, answer_key, options):
    #print("in check_speech_recognition... user_answer:", user_answer, " answer_key:", answer_key)
    # Placeholder function to check speech recognition answers
    error = False
    score = 0
    if user_answer.strip().lower() == answer_key.strip().lower():
        score += 5
    else:
        error = True
        
    return {"error_flag": error, "score": score}
    #return user_answer.strip().lower() == answer_key.strip().lower()

def check_words_select(user_answer, answer_key, options):
   # user answer is a string separated by slashes
    # answer key is a string separated by slashes
    error = True
    # iterate through each answer in the answer key
    # and ensure that each answer key is in the user answer
    score = 0
    #print("in check_words_select... user_answer:", user_answer, " answer_key:", answer_key)
    answer_key_parts = [part.strip().lower() for part in answer_key.split('/')]
    #print("answer_key_parts:", answer_key_parts)
   
    user_answer_parts = [part.strip().lower() for part in user_answer.split('/')]
    #print("user_answer_parts:", user_answer_parts)
    
    all_correct = True
    for answer_key_part in answer_key_parts:
        if answer_key_part not in user_answer_parts:
            all_correct = False
            
    if all_correct:
        error = False
            
    #print("check_words_select  result... error:", error, " score:", score, " all_correct:", all_correct)
    return {"error_flag": error, "score": score}

def check_dropdown(user_answer, answer_key, options):
    # Placeholder function to check dropdown answers
    #print("in check_dropdown... user_answer:", user_answer, " answer_key:", answer_key)
    user_answer_parts = [part.strip().lower() for part in user_answer.split('/')]
    #print("user_answer_parts:", user_answer_parts)
    answer_key_parts = [part.strip().lower() for part in answer_key.split('/')]
    #print("answer_key_parts:", answer_key_parts)
    
    # if lengths of the two parts are not the same, 
    if len(user_answer_parts) != len(answer_key_parts):
        return {"error_flag": True, "score": 0}
    #print("Lengths match, proceeding to compare parts...")
    # go through each part and compare, element by element
    error = False
    score = 0
    for user_part, answer_part in zip(user_answer_parts, answer_key_parts):
        if user_part == answer_part:
            score += 5
        else:
            error = True
    #print("check_dropdown  result... error:", error, " score:", score)
    #print("Returning result from check_dropdown...")
    return {"error_flag": error, "score": score}
    #return user_answer.strip().lower() == answer_key.strip().lower()

# A sentence scramble can accept several orders, saved in answer_key joined by "*" (e.g. "1/2/3/4*3/2/1/4"
# when sentences 1 and 3 are the same line). Must match the note in the teacher app's New/Edit Question.
SENTENCE_SCRAMBLE_ORDER_SEPARATOR = "*"

def _normalize_order(order):
    # "1 / 2/3 " -> "1/2/3"
    return "/".join(part.strip() for part in (order or "").split("/")).lower()

def check_sentence_scramble(user_answer, answer_key, options):
    # The student's order (the sentences' original positions, "2/1/3/4") is correct when it's any of the
    # accepted orders in answer_key.
    accepted = {_normalize_order(order) for order in (answer_key or "").split(SENTENCE_SCRAMBLE_ORDER_SEPARATOR)}
    accepted.discard("")
    error = _normalize_order(user_answer) not in accepted
    return {"error_flag": error, "score": 0 if error else 5}

def _normalize_writing(text):
    # Ignore differences students can't see or don't control: line breaks and runs of spaces,
    # and curly vs straight quotes (phones often type ’ instead of ').
    text = (text or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(text.split())

# A writing question can accept several answers, saved in answer_key joined by "*".
# Must match WRITING_ANSWER_SEPARATOR in the teacher app.
WRITING_ANSWER_SEPARATOR = "*"

def check_writing(user_answer, answer_key, options):
    # Writing (format 13): the student edits the given text in a textarea; it's correct when the
    # edited text matches any of the accepted answers. Case and punctuation count (fixing them is
    # part of the exercise), but spacing, line breaks and quote styles don't.
    accepted = {_normalize_writing(key) for key in (answer_key or "").split(WRITING_ANSWER_SEPARATOR)}
    accepted.discard("")
    error = _normalize_writing(user_answer) not in accepted
    return {"error_flag": error, "score": 0 if error else 5}

def check_shadowing_question(token):
    """A Speaking question (14) or an older Shadowing question (9): the take scored by /api/shadowing/assess_question/, found
    by its one-time token (used up here, so a take counts once). No (or an expired) take = 0."""
    import json

    from django.conf import settings

    from .shadowing_views import question_take_key

    key = question_take_key(str(token or "").strip())
    raw = settings.R_CONN.get(key) if token else None
    if not raw:
        return {"error_flag": True, "score": 0, "shadowing_results": None}
    settings.R_CONN.delete(key)
    take = json.loads(raw)
    return {
        "error_flag": not take["passed"],
        "score": take["points"],
        "shadowing_results": {k: take[k] for k in ("pct", "basis", "points", "max_points", "passed")},
    }


def check_phonics_question(token):
    """A Phonics question (format 15): the take scored by /api/phonics/assess_question/, found by its
    one-time token (used up here). No (or an expired) take = 0."""
    import json

    from django.conf import settings

    from .phonics_views import question_take_key

    key = question_take_key(str(token or "").strip())
    raw = settings.R_CONN.get(key) if token else None
    if not raw:
        return {"error_flag": True, "score": 0, "phonics_results": None}
    settings.R_CONN.delete(key)
    take = json.loads(raw)
    return {
        "error_flag": not take["passed"],
        "score": take["points"],
        "phonics_results": {k: take[k] for k in ("points", "max_points", "passed", "feedback")},
    }


def check_slow_speaking_question(token):
    """A Slow Speaking question (format 17): the take scored by /api/slow_speaking/assess_question/,
    found by its one-time token (used up here). No (or an expired) take = 0."""
    import json

    from django.conf import settings

    from .slow_speaking_views import question_take_key

    key = question_take_key(str(token or "").strip())
    raw = settings.R_CONN.get(key) if token else None
    if not raw:
        return {"error_flag": True, "score": 0, "slow_speaking_results": None}
    settings.R_CONN.delete(key)
    take = json.loads(raw)
    return {
        "error_flag": not take["passed"],
        "score": take["points"],
        "slow_speaking_results": {k: take[k] for k in ("points", "max_points", "passed", "feedback")},
    }


def check_answer(format, user_answer, answer_key):
    # Placeholder function to check if the user's answer is correct
    #print("Checking answer... format:", format, " user_answer:", user_answer, " answer_key:", answer_key)
    results = {}
    if format == 1:   #cloze
        #print("Checking cloze answer...")
        cloze_question_results = check_cloze(user_answer, answer_key, options=[])
        results = {
            "error_flag": any(result["error_flag"] for result in cloze_question_results),
            "score": sum(result["score"] for result in cloze_question_results),
            "cloze_question_results": cloze_question_results,
        }
        #return results
    elif format == 2:  #button cloze
        #print("Checking button cloze answer...")
        button_cloze_results = check_cloze(user_answer, answer_key, options=[]) # use check_cloze for button cloze as well since the logic is the same, just different UI
        results = {
            "error_flag": any(result["error_flag"] for result in button_cloze_results),
            "score": sum(result["score"] for result in button_cloze_results),
            "cloze_question_results": button_cloze_results,
        }
    elif format == 3:  #button select
        #print("Checking button select answer...")
        results = check_button_select(user_answer, answer_key, options=[])
        #return results
    
    elif format == 4:  #radio
        #print("Checking radio answer...")
        results = check_radio(user_answer, answer_key, options=[])
        #return results
        
    elif format == 5:  #radio
        #print("Checking check_box answer...")
        results = check_checkbox(user_answer, answer_key, options=[])
        #return results
    
    elif format == 6:  #words scramble
        #print("Checking word_scramble answer...")
        results = check_words_scramble(user_answer, answer_key, options=[])
        #return results
    elif format == 7:  #speech recognition
        results = check_speech_recognition(user_answer, answer_key, options=[])
        
    elif format == 8:  #words select
        #print("Checking word_select answer... user_answer:", user_answer, " answer_key:", answer_key)
        results = check_words_select(user_answer, answer_key, options=[])
        #print("word_select results:", results)
        #return results
        
    elif format in (9, 14):  #speaking (14; with or without Shadowing) and older shadowing (9): user_answer is the token from /api/shadowing/assess_question/
        results = check_shadowing_question(user_answer)

    elif format == 15:  #phonics: user_answer is the token from /api/phonics/assess_question/
        results = check_phonics_question(user_answer)

    elif format == 17:  #slow speaking: user_answer is the token from /api/slow_speaking/assess_question/
        results = check_slow_speaking_question(user_answer)

    elif format == 10:  #dropdowns
        print("Checking drop_down answer... user_answer:", user_answer, " answer_key:", answer_key)
        results = check_dropdown(user_answer, answer_key, options=[])
        print("check drop_down results:", results)
        #return results
        
    elif format == 12:  #sentence scramble
        #print("Checking sentence scramble answer... user_answer:", user_answer, " answer_key:", answer_key)
        results = check_sentence_scramble(user_answer, answer_key, options=[])
        #print("sentence scramble results:", results)

    elif format == 13:  #writing
        results = check_writing(user_answer, answer_key, options=[])

    elif format == 16:  #IPA cloze: answers typed in IPA, "|"-joined (api/ipa_cloze.py)
        from api.ipa_cloze import check_ipa_cloze
        results = check_ipa_cloze(user_answer, answer_key)
        
    return results
        
        
    