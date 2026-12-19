from .models import Notification


def organizer_registration_notifications(request):
    profile_id = request.session.get("user_id")
    if not profile_id:
        return {
            "organizer_registration_unread_count": 0,
            "unread_notification_count": 0,
        }

    return {
        "organizer_registration_unread_count": Notification.objects.filter(
            recipient_id=profile_id,
            recipient__role="organizer",
            is_read=False,
            url="/organizer/registrations/",
        ).count(),
        "unread_notification_count": Notification.objects.filter(
            recipient_id=profile_id,
            is_read=False,
        ).count(),
    }
