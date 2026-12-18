from django.urls import path

from . import views


app_name = 'questions'


urlpatterns = [
    path('quest/<int:quest_id>/', views.QuestionListView.as_view(), name='list'),
    path('quest/<int:quest_id>/create/<str:question_type>/', views.QuestionCreateView.as_view(), name='create'),
    path('quest/<int:quest_id>/<int:pk>/update/', views.QuestionUpdateView.as_view(), name='update'),
    path('quest/<int:quest_id>/<int:pk>/delete/', views.QuestionDeleteView.as_view(), name='delete'),
    path('quest/<int:quest_id>/<int:pk>/move/<str:direction>/', views.QuestionMoveView.as_view(), name='move'),
    path('quest/<int:quest_id>/table/', views.QuestionTableView.as_view(), name='table'),

    # A script-capable answer is downloaded through here rather than linked at its storage URL,
    # so that HTML or SVG a student uploaded is never opened as a page in a marker's session.
    path('answer/<int:pk>/download/', views.answer_file_download, name='answer_file_download'),
    # The file saved with a student's draft answer, removed from the submission page (#2925).
    path('answer/<int:pk>/delete-file/', views.ajax_delete_draft_answer_file, name='ajax_delete_draft_answer_file'),
    # The same for a question's solution file, which can be of any type too (#2924).
    path('<int:pk>/solution/download/', views.solution_file_download, name='solution_file_download'),
    # The X beside an answer in the marking table, which marks it wrong (#2933).
    path('answer/<int:pk>/mark/', views.ajax_mark_answer, name='ajax_mark_answer'),
]
