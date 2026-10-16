package com.cyberdeck.deckd

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * The cyberdeck's look, shared with the deck's own window (pi/cyberdeck/front.html): the same palette, tiles with a coloured
 * edge, pill chips, uppercase dim labels.
 */
object Deck {
    val Bg = Color(0xFF0A0E14); val Panel = Color(0xFF161C26); val Key = Color(0xFF26303E)
    val Text = Color(0xFFEBF0F5); val Dim = Color(0xFF788796)
    val Acc = Color(0xFF3CC8BE); val Ok = Color(0xFF46D26E); val Warn = Color(0xFFF0B432); val Bad = Color(0xFFE14646)
    val Coral = Color(0xFFF0785A)
    val colors = darkColorScheme(primary = Acc, onPrimary = Bg, background = Bg, surface = Panel, onSurface = Text, secondary = Key)
}

@Composable
fun DeckTheme(content: @Composable () -> Unit) = MaterialTheme(colorScheme = Deck.colors, content = content)

/** A section label the way the deck's pages write them: small, spaced, dim, uppercase. */
@Composable
fun DeckLabel(text: String, modifier: Modifier = Modifier) =
    Text(text.uppercase(), color = Deck.Dim, fontSize = 11.sp, letterSpacing = 1.sp, modifier = modifier)

/** A tile: a panel with a coloured edge on the left (good / warn / bad / neutral), a label and a value. */
@Composable
fun DeckTile(label: String, value: String, edge: Color = Deck.Key, modifier: Modifier = Modifier, onClick: (() -> Unit)? = null) {
    Card(colors = CardDefaults.cardColors(containerColor = Deck.Panel), shape = RoundedCornerShape(12.dp),
         modifier = modifier.then(if (onClick != null) Modifier.clickable { onClick() } else Modifier)) {
        Row(Modifier.padding(0.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.padding(start = 6.dp, top = 8.dp, bottom = 8.dp).background(edge, RoundedCornerShape(3.dp)).padding(start = 3.5.dp)) {}
            Column(Modifier.padding(start = 10.dp, end = 12.dp, top = 8.dp, bottom = 8.dp)) {
                DeckLabel(label)
                Text(value, color = if (edge == Deck.Key) Deck.Text else edge, fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
            }
        }
    }
}

/** A pill chip, lit when on (like the MAP SET tab's layer chips). */
@Composable
fun DeckChip(text: String, on: Boolean, warn: Boolean = false, onClick: () -> Unit) {
    val bg = if (on) (if (warn) Deck.Warn else Deck.Acc) else Deck.Key
    Text(text, color = if (on) Deck.Bg else Deck.Text, fontSize = 13.sp, fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
         modifier = Modifier.background(bg, RoundedCornerShape(999.dp)).clickable { onClick() }.padding(horizontal = 12.dp, vertical = 7.dp))
}

/** A tool card on the home screen: title in its accent, a line of text, a chevron. */
@Composable
fun DeckCard(title: String, text: String, accent: Color = Deck.Acc, onOpen: (() -> Unit)? = null, content: (@Composable () -> Unit)? = null) {
    Card(colors = CardDefaults.cardColors(containerColor = Deck.Panel), shape = RoundedCornerShape(14.dp),
         modifier = Modifier.fillMaxWidth().then(if (onOpen != null) Modifier.clickable { onOpen() } else Modifier)) {
        Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(title, color = accent, fontSize = 19.sp, fontWeight = FontWeight.Bold)
                if (text.isNotBlank()) Text(text, color = Deck.Dim, fontSize = 13.sp, modifier = Modifier.padding(top = 4.dp))
                content?.invoke()
            }
            if (onOpen != null) Text("›", color = accent, fontSize = 30.sp, modifier = Modifier.padding(start = 12.dp))
        }
    }
}
