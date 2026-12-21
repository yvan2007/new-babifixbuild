from django.urls import path

from .consumers import (
    AdminEventsConsumer,
    ChatConsumer,
    ClientEventsConsumer,
    LiveTrackingConsumer,
    PrestataireEventsConsumer,
    SOSAlertsConsumer,
)
from .consumers_realtime import RealtimeUpdatesConsumer

websocket_urlpatterns = [
    path('ws/admin/events/', AdminEventsConsumer.as_asgi()),
    path('ws/client/events/', ClientEventsConsumer.as_asgi()),
    path('ws/prestataire/events/', PrestataireEventsConsumer.as_asgi()),
    path('ws/chat/<int:conv_id>/', ChatConsumer.as_asgi()),
    path('ws/tracking/<int:mission_id>/', LiveTrackingConsumer.as_asgi()),
    path('ws/sos-alerts/', SOSAlertsConsumer.as_asgi()),
    # Flux temps réel générique (push services Flutter) → corrige
    # "No route found for path 'ws/realtime/'".
    path('ws/realtime/', RealtimeUpdatesConsumer.as_asgi()),
]
