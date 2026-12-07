"""Learning portal: documents people read and sign, packets and rules that
assign them, access codes, sign-offs. Schema: migration 0109."""

# the wiki space whose pages learning documents link to
LEARNING_SPACE_KEY = "learning"

# the role migration 0109 seeds for people who manage Learning; hidden from
# every role list and picker while Learning is off (access/resources.py)
LEARNING_ADMIN_ROLE = "learning_admin"
