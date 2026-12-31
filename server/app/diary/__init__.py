"""Wildlife diary: visits by animal, worked out from the clips' tags.

counting.py does the sums and router.py serves them at /api/diary.
Nothing is stored: the figures follow the tags as they are changed.
"""

from .router import router

__all__ = ["router"]
