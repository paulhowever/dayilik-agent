"""`dayilik eval`: when the model's answer is wrong in a known way, does the wrong thing reach the plan or the reply?

tasks.py has the messages, the plans and the right answers; faults.py breaks an answer in one named way; play.py sends
the message through the production dispatcher on a temporary base; oracle.py names the outcome from the base before and
after; report.py counts. README.md says what the numbers mean and what they do not.
"""
