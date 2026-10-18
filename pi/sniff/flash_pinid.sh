#!/usr/bin/env bash
export PATH=$HOME/.local/bin:$PATH
rm -f ~/flash_pinid.done
{ date; deckctl flash giga giga_deck_pro; echo "rc=$?"; date; } > ~/flash_pinid.log 2>&1
touch ~/flash_pinid.done
