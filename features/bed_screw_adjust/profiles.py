"""Community reference geometry, loaded by the on-demand wizard only.

These are probing/support reference locations, not measured response shapes.
Installed screws_tilt_adjust geometry takes precedence. Do not scale one model's
coordinates to another. Stock/modded hardware still requires physical validation.
"""
PROFILES = {
    'k2': {
        'points': ((30,30),(230,30),(230,230),(30,230)),
        'clockwise_mm_per_turn': .7,
        'source': 'grant0013 K2-Screws-Tilt K2 reference (CW-M4)',
        'url': 'https://github.com/grant0013/K2-Screws-Tilt#configuration',
    },
    'k2pro': {
        'points': ((8,60),(290,60),(290,240),(8,240)),
        'clockwise_mm_per_turn': .7,
        'source': 'kern2011 k2_Pro-improvements reference (CW-M4)',
        'url': 'https://github.com/kern2011/k2_Pro-improvements/blob/main/features/screws_tilt_adjust/screws_tilt_adjust.cfg',
    },
    'k2plus': {
        'points': ((45,28),(307,28),(307,314),(45,314)),
        'clockwise_mm_per_turn': .7,
        'source': 'Jamin Collins K2 Plus reference (CW-M4)',
        'url': 'https://github.com/jamincollins/k2-improvements/blob/main/features/screws_tilt_adjust/screws_tilt_adjust.cfg',
    },
}
NAMES = ('Front-left knob','Front-right knob','Rear-right knob','Rear-left knob')

MODEL_CODES = {'F021':'k2','F012':'k2pro','F008':'k2plus'}
MODEL_NAMES = {'k2':'Creality K2','k2pro':'Creality K2 Pro','k2plus':'Creality K2 Plus'}
MODEL_WIDTHS = {'k2':260,'k2pro':300,'k2plus':350}


def model_key(name):
    import re
    return re.sub(r'[^a-z0-9]','',str(name).lower()).removeprefix('creality').removesuffix('combo')


def identify_model(settings, label='', profile_code='', headers=()):
    """Firmware/installer IDs first; constrain label fallback with travel geometry.

    This is identity evidence, not an assertion that a printer is unmodified.
    Do not identify a model from MCU type or mesh dimensions alone.
    """
    import math
    import re
    codes=[]
    if profile_code:
        if profile_code not in MODEL_CODES:raise ValueError('Unknown installation model code')
        codes.append((profile_code,'installation profile'))
    for path,line in headers:
        match=re.fullmatch(r'\s*#\s*(F008|F012|F021)\s*',line)
        if match:codes.append((match[1],str(path)))
    if len({code for code,_ in codes})>1:
        raise ValueError('Printer model identifiers disagree; verify the installed hardware profile')
    if codes:
        code,source=codes[0];key=MODEL_CODES[code]
    else:
        key=model_key(label);code='';source='installation label and configured travel'
        if key not in PROFILES:
            if settings.get('screws_tilt_adjust'):
                return {'key':'custom','name':str(label) or 'Custom printer','code':'','source':'explicit screw configuration'}
            raise ValueError('Printer model is unknown; no screw profile was selected')
    if not settings.get('screws_tilt_adjust'):
        try:
            maximum=float(settings['stepper_x']['position_max'])
            if not math.isfinite(maximum) or not MODEL_WIDTHS[key]-2<=maximum<=MODEL_WIDTHS[key]+15:
                raise ValueError('Printer identity does not match configured X travel; verify the screw profile')
        except (KeyError,TypeError):
            raise ValueError('Configured X travel is required to verify printer identity') from None
    return {'key':key,'name':MODEL_NAMES[key],'code':code,'source':source}
