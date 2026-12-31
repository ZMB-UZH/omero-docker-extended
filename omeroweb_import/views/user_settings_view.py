from omeroweb.decorators import login_required

from omero_plugin_common.web_views import require_non_root_user, save_settings_response

from ..services.data_store import save_user_settings
from ..strings import errors, messages
from .utils import current_username


@login_required()
@require_non_root_user
def save_settings(request, conn=None, _url=None, **kwargs):
    """Inputs: OMERO request and connection. Output: this plugin's saved preferences."""
    return save_settings_response(
        request, current_username(request, conn), save_user_settings, errors, messages
    )
