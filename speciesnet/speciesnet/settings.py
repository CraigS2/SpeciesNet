from pathlib import Path
import os, logging

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get('SECRET_KEY')

#ALLOWED_HOSTS = ['*']
ALLOWED_HOSTS = [os.environ['ALLOWED_HOST1'], os.environ['ALLOWED_HOST2'], 
                 os.environ['ALLOWED_HOST3'], os.environ['ALLOWED_HOST4']]
#CSRF_TRUSTED_ORIGINS = ['http://localhost', 'http://127.0.0.1']
CSRF_TRUSTED_ORIGINS = [os.environ['CSRF_TRUSTED_ORIGIN1'], os.environ['CSRF_TRUSTED_ORIGIN2'], 
                        os.environ['CSRF_TRUSTED_ORIGIN3'], os.environ['CSRF_TRUSTED_ORIGIN4']]

###############################################
# SITE_ID and SITE_DOMAIN must be aligned     #
# site1 configures aquarist species           #
# site2 configures cares species              #
###############################################

SITE_ID = int(os.getenv('SITE_ID', 1))
SITE_DOMAIN = os.getenv('SITE_DOMAIN', 'your_domain.example.com')

site_domain_1 = 'aquarist.example.com'
site_domain_2 = 'cares.example.com'
if SITE_ID==1:
    site_domain_1 = SITE_DOMAIN
else:
    site_domain_2 = SITE_DOMAIN

# Footer text per site-legal-notice-asn.md / site-legal-notice-cso.md
# ("Footer (one line on every page)") - rendered in templates/main.html.
# Set per deployment in .env - no real site name/ownership text lives in source.
COPYRIGHT_TEXT = os.getenv('COPYRIGHT_TEXT', '')
DISPLAY_TERMS_LICENSE_PRIVACY = os.getenv('DISPLAY_TERMS_LICENSE_PRIVACY', 'False') == 'True'

# Who runs the site, shown on the Terms/License/Privacy pages - set per
# deployment in .env rather than hardcoding a real name in source.
SITE_OWNER_DISPLAY_TEXT = os.getenv('SITE_OWNER_DISPLAY_TEXT', 'Site Owner Name')

SITE_CONFIGS = {
    1: {
        'name': 'Aquarist Species',
        'domain': site_domain_1,
        #'logo': 'site1/logo.png',  # Path relative to static/
        #'primary_color': 'rgb(152, 199, 231)',  # ASN blue
        #'secondary_color': '#6c757d',
        #'contact_email': 'contact@aquarist.example.com',
        'main_css': 'styles/site1/asn_main.css',
        'navbar_template': 'site1/navbar.html',
        'home_template': 'species/site1/home.html',
        'about_us': 'species/site1/about_us.html',
        'terms_template': 'species/site1/terms_of_use.html',
        'legal_notice_template': 'species/site1/legal_notice.html',
        'privacy_template': 'species/site1/privacy_policy.html',
        'footer_copyright': COPYRIGHT_TEXT,
        'footer_shows_terms_license_privacy': DISPLAY_TERMS_LICENSE_PRIVACY,
    },
    2: {
        'name': 'CARES Species',
        'domain': site_domain_2,
        #'logo': 'site2/logo.png',
        #'primary_color': 'rgb(183, 208, 189)',  # CARES green
        #'secondary_color': '#ffc107',
        #'contact_email': 'contact@cares.example.com',
        'main_css': 'styles/site2/cares_main.css',
        'navbar_template': 'site2/navbar.html',
        'home_template': 'species/site2/home.html',
        'about_us': 'species/site2/about_us.html',
        'terms_template': 'species/site2/terms_of_use.html',
        'legal_notice_template': 'species/site2/legal_notice.html',
        'privacy_template': 'species/site2/privacy_policy.html',
        'footer_copyright': COPYRIGHT_TEXT,
        'footer_shows_terms_license_privacy': DISPLAY_TERMS_LICENSE_PRIVACY,
    }
}

CURRENT_SITE_CONFIG = SITE_CONFIGS.get(SITE_ID, SITE_CONFIGS[1])

#########################################################
# DEBUG environment variable shared with nginx-certbot  #
# configure as 0 (False) or 1 (True)                    #
#########################################################

DEBUG = False
if (os.environ['DEBUG'] == 'True'):
    DEBUG = True
elif (os.environ['DEBUG'] == '1'):
    DEBUG = True
print ('DEBUG = ' + str(DEBUG))

DEBUG_TOOLBAR = False
if (os.environ['DEBUG_TOOLBAR'] == 'True'):
    DEBUG_TOOLBAR = True

if DEBUG and DEBUG_TOOLBAR:
    def show_toolbar(request):
        return True
    DEBUG_TOOLBAR_CONFIG = {
        "SHOW_TOOLBAR_CALLBACK" : show_toolbar,
    }
    print ('DEBUG_TOOLBAR is enabled!')

_default_email_backend = (
    "django.core.mail.backends.console.EmailBackend" if DEBUG
    else "django.core.mail.backends.smtp.EmailBackend"
)
# EMAIL_BACKEND in .env overrides the DEBUG-based default — needed for staging
# (DEBUG=1, like dev) to still send real SMTP traffic to Mailpit instead of
# printing to the console. Leave unset anywhere the default is correct.
EMAIL_BACKEND = os.environ.get('EMAIL_BACKEND', _default_email_backend)

if os.environ.get('EMAIL_USE_TLS', 'True') == "True":
    EMAIL_USE_TLS = True
else:
    EMAIL_USE_TLS = False


### email configuration ###

EMAIL_HOST = os.environ.get('EMAIL_HOST', 'smtp.gmail.com')
EMAIL_PORT = os.environ.get('EMAIL_PORT', 587)
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', 'user@example.com')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', 'unsecure')
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'user@example.com')
EMAIL_SUBJECT_PREFIX = ""


### Admin notification email (used for sync error alerts) ###

ADMIN_EMAIL = os.environ.get('ADMIN_EMAIL', '')

### BCC recipients for all pending-action emails (new reg, status change, etc.) ###
### Comma-separated list in .env, e.g.: EMAIL_BCC_ADDRESSES=alice@example.com,bob@example.com ###

EMAIL_BCC_ADDRESSES = [
    addr.strip() for addr in os.environ.get('EMAIL_BCC_ADDRESSES', '').split(',') if addr.strip()
]

### logging ###

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'standard': {
            'format': '[%(asctime)s] [%(levelname)s] [%(name)s:%(lineno)s] %(message)s',
            'datefmt': '%Y-%m-%d %H:%M:%S',
        },
        'error': {
            'format': '[%(asctime)s] [%(levelname)s] [%(name)s.%(funcName)s:%(lineno)s] %(message)s',
            'datefmt': '%Y-%m-%d %H:%M:%S',
        },
    },
    'handlers': {
        'console': {
            'level': 'INFO',
            'class': 'logging.StreamHandler',
            'formatter': 'standard',
        },
        'error_console': {
            'level': 'ERROR',
            'class': 'logging.StreamHandler',
            'formatter': 'error',
        },
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.server': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.request': {
            'handlers': ['console', 'error_console'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.security': {
            'handlers': ['console', 'error_console'],
            'level': 'INFO',
            'propagate': False,
        },
    },
    # root logger catches everything not specified above. 'console' (level
    # INFO) already emits ERROR-level records, so adding 'error_console' here
    # duplicated every error-level log line.
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
}

### Apps and Middleware ###

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'crispy_forms',
    'crispy_bootstrap5',
    'species.apps.SpeciesConfig',
    'allauth',
    'allauth.account',
    'allauth.socialaccount',
    'allauth.socialaccount.providers.google',
    'django_recaptcha',
    'django.contrib.sites',
    'rest_framework',
    'corsheaders',
    'django_celery_beat',
    'django_celery_results',
    'pending_actions.apps.PendingActionsConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    "allauth.account.middleware.AccountMiddleware",
]

# order for middleware affects toolbar 
# for some debugging may need higher in list

if DEBUG and DEBUG_TOOLBAR:
    INSTALLED_APPS = INSTALLED_APPS + ['debug_toolbar',]
    MIDDLEWARE = MIDDLEWARE + ['debug_toolbar.middleware.DebugToolbarMiddleware',]

### Authentication ###

SECURE_REFERRER_POLICY= "strict-origin-when-cross-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY="same-origin-allow-popups"
GOOGLE_OAUTH_LINK = os.environ.get('GOOGLE_OAUTH_LINK', 'unsecure')
SOCIALACCOUNT_PROVIDERS = {
    'google': {
        'SCOPE': [
            'profile',
            'email',
        ],
        'AUTH_PARAMS': {
            'access_type': 'online',
        },
        'OAUTH_PKCE_ENABLED': True,
        'FETCH_USERINFO': True
    }
}

SOCIALACCOUNT_EMAIL_AUTHENTICATION=True
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT=True
SOCIALACCOUNT_LOGIN_ON_GET=True
SOCIALACCOUNT_ALLOW_SIGNUPS = os.environ.get('ACCOUNT_SIGNUP_ENABLED', 'True') == 'True'
ACCOUNT_AUTHENTICATED_LOGIN_REDIRECTS = True
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"
LOGIN_URL = "/login/"
ACCOUNT_FORMS = {
    'signup': 'species.forms.CustomSignupForm',
    'reset_password': 'species.forms.CustomResetPasswordForm',
}

ACCOUNT_ADAPTER = 'species.adapters.SpeciesNetAccountAdapter'

ACCOUNT_AUTHENTICATION_METHOD = "username_email"
ACCOUNT_CONFIRM_EMAIL_ON_GET = os.environ.get('ACCOUNT_CONFIRM_EMAIL_ON_GET', 'False')
ACCOUNT_EMAIL_REQUIRED = True
ACCOUNT_EMAIL_VERIFICATION = os.environ.get('ACCOUNT_EMAIL_VERIFICATION', 'none')
ACCOUNT_SIGNUP_ENABLED = os.environ.get('ACCOUNT_SIGNUP_ENABLED', 'True') == 'True'
# print ('Settings ACCOUNT_SIGNUP_ENABLED: ' + str(ACCOUNT_SIGNUP_ENABLED))
ACCOUNT_ALLOW_REGISTRATION = os.environ.get('ACCOUNT_ALLOW_REGISTRATION', 'True') == 'True'
ACCOUNT_LOGIN_ON_EMAIL_CONFIRMATION = True
ACCOUNT_LOGIN_ON_PASSWORD_RESET = True
ACCOUNT_LOGOUT_ON_GET = True
ACCOUNT_SESSION_REMEMBER = True
ACCOUNT_EMAIL_SUBJECT_PREFIX = ""
ACCOUNT_DEFAULT_HTTP_PROTOCOL='https'
ACCOUNT_CHANGE_EMAIL = True

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

RECAPTCHA_PUBLIC_KEY = os.environ.get('RECAPTCHA_PUBLIC_KEY', 'unsecure')
RECAPTCHA_PRIVATE_KEY = os.environ.get('RECAPTCHA_PRIVATE_KEY', 'unsecure')

AUTHENTICATION_BACKENDS = [
    # Needed to login by username in Django admin, regardless of `allauth`
    'django.contrib.auth.backends.ModelBackend',

    # `allauth` specific authentication methods, such as login by e-mail
    'allauth.account.auth_backends.AuthenticationBackend',
]

### Session Timing ###

SESSION_COOKIE_AGE = 120960000   # 120960000 generous - Keeps users logged in for a long time

### Crispy Forms and Bootstrap CSS ###

CRISPY_ALLOWED_TEMPLATE_PACKS = "bootstrap5"
CRISPY_TEMPLATE_PACK = "bootstrap5"

ROOT_URLCONF = 'speciesnet.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [
            BASE_DIR / 'templates'
        ],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'django.template.context_processors.request',
                'species.context_processors.site_config',
                'species.context_processors.environment_vars',            
            ],
        },
    },
]

### WSGI - Web Server Gateway Interface ###

WSGI_APPLICATION = 'speciesnet.wsgi.application'

CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'redis://localhost:6379/0')
CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', 'django-db')
CELERY_RESULT_EXPIRES = int(os.environ.get('CELERY_RESULT_EXPIRES_DAYS', '30')) * 86400
CELERY_TASK_ALWAYS_EAGER = os.environ.get('CELERY_TASK_ALWAYS_EAGER', 'False') == 'True'
CELERY_TASK_EAGER_PROPAGATES = os.environ.get('CELERY_TASK_EAGER_PROPAGATES', 'True') == 'True'
CELERY_TASK_DEFAULT_QUEUE = os.environ.get('CELERY_TASK_DEFAULT_QUEUE', 'default')
CELERY_TASK_QUEUES = {
    'default': {},
    'emails': {},
    # Reserved for future species-sync work; no sync tasks are implemented in this PR.
    'sync': {},
}
CELERY_BEAT_SCHEDULER = 'django_celery_beat.schedulers:DatabaseScheduler'
PENDING_ACTION_BASE_URL = os.environ.get('PENDING_ACTION_BASE_URL', os.environ.get('SITE2_URL') or os.environ.get('SITE1_URL') or 'http://localhost:8000')

### Database Configuration ###

# Default Django sqlite3 Database
# DATABASES = {
#     'default': {
#         'ENGINE': 'django.db.backends.sqlite3',
#         #'NAME': BASE_DIR / 'db.sqlite3',
#         'NAME': os.path.join(BASE_DIR, 'db.sqlite3'),
#     }
# }

# mariadb production Database
db_engine = os.environ.get('DATABASE_ENGINE', 'django.db.backends.mysql')
DATABASES = {
    'default': {
        'ENGINE': db_engine,
        'NAME': os.environ.get('DATABASE_NAME', 'speciesnet'),
        'USER': os.environ.get('DATABASE_USER', 'mysqluser'),
        'PASSWORD': os.environ.get('DATABASE_PASSWORD', 'unsecure'),
        'HOST': os.environ.get('DATABASE_HOST', 'db'),
        'PORT': os.environ.get('DATABASE_PORT', '3306'),
    }
}
if 'mysql' in db_engine:
    DATABASES['default']['OPTIONS'] = {'charset': 'utf8mb4'}

### Custom User Model ###

AUTH_USER_MODEL = 'species.User'
ACCOUNT_USER_MODEL_USERNAME_FIELD='username'  # Allauth integration with custom user model

### Password validation ###

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Raffle feature - CSV file stored in the persistent media volume

RAFFLE_CSV_PATH         = os.path.join('/media/', 'raffle_entries.csv')
RAFFLE_SPECIES_CSV_PATH = os.path.join('/media/', 'raffle_species.csv')

### Internationalization ###

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

### Static and Media File Configuration ###

STATIC_ROOT = '/static/'
STATIC_URL  = '/static/'
STATICFILES_DIRS = [os.path.join(BASE_DIR,'static')]

MEDIA_ROOT = '/media/'
MEDIA_URL = '/media/'

# Static files (CSS, JavaScript, Images)
# STATIC_ROOT defines the absolute path where 'collectstatic' will be populated
# STATIC_URL defines the url used by the nginx webserver to serve up static files
# STATIC_FILES_DIRs defines additional project folders for static files
# Default is to include the project app folder: ./speciesnet/species/static

#STATICFILES_DIRS = [os.path.join(BASE_DIR,'species/static')]
#MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

### Default primary key field type ###

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

### Django REST Framework ###

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
        'rest_framework.authentication.BasicAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAdminUser',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 100,
}

### CORS Configuration ###

CORS_ALLOWED_ORIGINS = [
    'http://localhost:8000',
    'http://localhost:8001',
]

# Allow additional production origins via environment variables
SITE1_URL = os.environ.get('SITE1_URL', '')
SITE2_URL = os.environ.get('SITE2_URL', '')
if SITE1_URL:
    CORS_ALLOWED_ORIGINS.append(SITE1_URL)
if SITE2_URL:
    CORS_ALLOWED_ORIGINS.append(SITE2_URL)

### API Service Account ###

API_SERVICE_EMAIL = os.environ.get('API_SERVICE_EMAIL', 'api_service@localhost')
API_SERVICE_PASSWORD = os.environ.get('API_SERVICE_PASSWORD', 'changeme_in_production')

### Target API URL (Site2 URL for Site1, Site1 URL for Site2) ###

TARGET_API_URL = os.environ.get('TARGET_API_URL', 'http://localhost:8001')

### Admin notification email (used for sync error alerts) ###

ADMIN_EMAIL = os.environ.get('ADMIN_EMAIL', '')

### CARES Registration periodic review (Site 2) ###
# Days are counted from the registration's review anchor: last_report_date, else date_requested.
CARES_REG_REVIEW_DAYS = int(os.environ.get('CARES_REG_REVIEW_DAYS', '180'))    # due for review: campaigns email about it
CARES_REG_EXPIRE_DAYS = int(os.environ.get('CARES_REG_EXPIRE_DAYS', '365'))   # Approved and unconfirmed this long -> Expired
CARES_REG_CLOSE_DAYS = int(os.environ.get('CARES_REG_CLOSE_DAYS', '180'))     # Expired this long -> Closed
CARES_PENDING_RESPONSE_LINK_DAYS = int(os.environ.get('CARES_PENDING_RESPONSE_LINK_DAYS', '30'))   # "needs clarification" email link lifetime
CARES_SELF_REQUEST_THROTTLE_MINUTES = int(os.environ.get('CARES_SELF_REQUEST_THROTTLE_MINUTES', '60'))   # Registration Lookup: one email per address (and kind) per this long
CARES_SELF_REQUEST_DECLINED_DAYS = int(os.environ.get('CARES_SELF_REQUEST_DECLINED_DAYS', '90'))         # Registration Lookup: Declined registrations listed this long

### Aquarist Species periodic review (Site 1) ###
# Days are counted from SpeciesInstance.lastUpdated. Expiry is by unanswered requests, not a second setting.
SPECIES_INSTANCE_REVIEW_DAYS = int(os.environ.get('SPECIES_INSTANCE_REVIEW_DAYS', '180'))   # due for review: campaigns email about it

### ASN Partner Species API (site-wide, read-only - see               ###
### "ASN Partner Species API — Requirements.md"). Not to be confused   ###
### with the per-club auction.fish API key encryption below, which is  ###
### a separate, club-scoped integration.                               ###

# Comma-separated 'label:sha256hex' entries, e.g. 'auctionfish:3f5a...'.
# Empty means the API is off (SEC-6). Malformed entries are ignored.
# Generate entries with: python manage.py generate_partner_api_key <label>
PARTNER_API_KEYS = os.environ.get('PARTNER_API_KEYS', '')
PARTNER_API_THROTTLE_RATE = os.environ.get('PARTNER_API_THROTTLE_RATE', '120/hour')



### Per-club auction.fish API key encryption ###
# Root Fernet key protecting all per-club auction.fish API keys stored in the
# database.  MUST be a stable, backed-up secret — losing it permanently
# undecrypts all stored keys.  Generate with:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
FIELD_ENCRYPTION_KEY = os.environ.get('FIELD_ENCRYPTION_KEY', '')
